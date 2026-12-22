CREATE OR REPLACE FUNCTION inventory_operation_requires_posting() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.kind IN ('receive', 'adjust_in', 'adjust_out', 'transfer', 'hold', 'release_hold',
        'write_off', 'quarantine', 'release_batch', 'reserve', 'extend', 'cancel', 'consume', 'expire', 'invalidate')
        AND NOT EXISTS (SELECT 1 FROM inventory_posted WHERE operation_id = NEW.id) THEN
        RAISE EXCEPTION 'Inventory mutation requires a committed posting' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END
$$;
CREATE OR REPLACE FUNCTION public.inventory_apply_posting(operation_uuid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    op public.inventory_operation%ROWTYPE;
    lot public.inventory_batch%ROWTYPE;
    receipt public.inventory_receipt%ROWTYPE;
    balance public.inventory_balance%ROWTYPE;
    actor_role text;
    physical_change bigint := 0;
    held_change bigint := 0;
BEGIN
    -- Match the cross-domain catalog write lock used by the Django service.
    PERFORM pg_advisory_xact_lock(597813992763481172);
    SELECT * INTO STRICT op FROM public.inventory_operation WHERE id = operation_uuid FOR UPDATE;
    SELECT role INTO STRICT actor_role FROM public.staff_staffidentity
        WHERE id = op.actor_id AND enabled AND totp_nonce IS NOT NULL;
    IF op.kind NOT IN ('receive', 'adjust_in', 'adjust_out', 'write_off', 'transfer',
        'hold', 'release_hold', 'quarantine', 'release_batch')
        OR length(btrim(op.reason)) = 0
        OR (op.kind IN ('adjust_in', 'adjust_out', 'write_off', 'release_hold', 'release_batch')
            AND actor_role <> 'owner')
        OR (op.kind = 'transfer' AND actor_role NOT IN ('owner', 'manager'))
        OR actor_role NOT IN ('owner', 'manager', 'operator') THEN
        RAISE EXCEPTION 'Invalid inventory command or staff role' USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM public.inventory_location WHERE id IN (op.location_id, op.destination_id)
        ORDER BY id FOR UPDATE;
    IF op.location_id IS NULL OR (op.kind = 'transfer') <> (op.destination_id IS NOT NULL)
        OR op.location_id = op.destination_id OR EXISTS (
            SELECT 1 FROM public.inventory_location l WHERE l.id IN (op.location_id, op.destination_id)
            AND (NOT l.active OR (actor_role <> 'owner' AND NOT EXISTS (
                SELECT 1 FROM public.inventory_locationgrant g WHERE g.staff_id = op.actor_id AND g.location_id = l.id
            )))
        ) THEN
        RAISE EXCEPTION 'Invalid inventory location scope' USING ERRCODE = '23514';
    END IF;
    SELECT * INTO STRICT lot FROM public.inventory_batch WHERE id = op.batch_id FOR UPDATE;
    IF op.correction_of_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.inventory_operation original JOIN public.inventory_posted p ON p.operation_id = original.id
        WHERE original.id = op.correction_of_id AND original.batch_id = lot.id AND
            op.location_id IN (original.location_id, original.destination_id)
    ) THEN
        RAISE EXCEPTION 'Correction must reference a posting of this batch and location' USING ERRCODE = '23514';
    END IF;

    IF op.kind IN ('release_hold', 'release_batch') THEN
        IF NOT lot.synthetic OR NOT EXISTS (
            SELECT 1 FROM public.inventory_reviewer r
            WHERE r.staff_id = op.actor_id AND r.synthetic = lot.synthetic
                AND r.valid_until > statement_timestamp() AND length(btrim(r.qualification_reference)) > 0
                AND r.policy_reference = op.policy_reference AND length(btrim(r.policy_reference)) > 0
        ) OR NOT EXISTS (
            SELECT 1 FROM public.food_profiles_variantlabel l
            JOIN public.food_profiles_foodprofileversion v ON v.id = l.version_id
            JOIN public.catalog_productvariant sku ON sku.id = lot.variant_id
            JOIN public.catalog_product p ON p.id = sku.product_id
            WHERE l.id = lot.label_id AND p.food_profile_version_id = v.id
                AND v.state = 'approved' AND v.valid_until > statement_timestamp()
                AND v.synthetic AND v.checklist = 'IN-retail-2026-12-v1'
                AND p.status = 'published' AND sku.archived_at IS NULL
                AND v.reviewed_scope_revision = p.food_scope_revision
        ) OR lot.expiry_at IS NULL OR lot.expiry_at <= statement_timestamp()
            OR lot.provenance_reference = '' OR lot.date_policy_reference = ''
            OR lot.marked_date = '' OR length(btrim(op.evidence_reference)) = 0
            OR NOT EXISTS (
                SELECT 1 FROM public.inventory_location WHERE id = op.location_id
                    AND storage_policy_reference = op.policy_reference
            ) THEN
            RAISE EXCEPTION 'Inventory release conditions are incomplete' USING ERRCODE = '23514';
        END IF;
    END IF;
    INSERT INTO public.inventory_posted(operation_id) VALUES (op.id);

    IF op.kind IN ('quarantine', 'release_batch') THEN
        IF op.quantity <> 0 OR op.receipt_id IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM public.inventory_balance b JOIN public.inventory_receipt r ON r.id = b.receipt_id
                WHERE r.batch_id = lot.id AND b.location_id = op.location_id AND b.physical > 0
        ) THEN
            RAISE EXCEPTION 'Batch decision requires local physical stock' USING ERRCODE = '23514';
        END IF;
        IF op.kind = 'release_batch' AND EXISTS (
            SELECT 1 FROM public.inventory_balance b JOIN public.inventory_receipt r ON r.id = b.receipt_id
            JOIN public.inventory_location l ON l.id = b.location_id
            WHERE r.batch_id = lot.id AND b.physical > 0
                AND (NOT l.active OR l.storage_policy_reference <> op.policy_reference)
        ) THEN
            RAISE EXCEPTION 'All affected locations require an approved release policy' USING ERRCODE = '23514';
        END IF;
        UPDATE public.inventory_batch SET quarantined = op.kind = 'quarantine', revision = revision + 1 WHERE id = lot.id;
        IF op.kind = 'quarantine' THEN
            PERFORM public.inventory_quality_reservations(lot.id, NULL, true);
        END IF;
        RETURN;
    END IF;

    SELECT * INTO STRICT receipt FROM public.inventory_receipt WHERE id = op.receipt_id AND batch_id = lot.id;
    IF op.quantity < 1 OR op.quantity > 9007199254740991 THEN
        RAISE EXCEPTION 'Inventory posting requires positive units' USING ERRCODE = '23514';
    END IF;
    IF op.kind IN ('receive', 'adjust_in') THEN
        IF receipt.location_id <> op.location_id OR receipt.quantity <> op.quantity
            OR receipt.received_by_id <> op.actor_id OR EXISTS (
                SELECT 1 FROM public.inventory_balance WHERE receipt_id = receipt.id
            ) THEN
            RAISE EXCEPTION 'Receipt already posted or mismatched' USING ERRCODE = '23514';
        END IF;
        INSERT INTO public.inventory_balance(receipt_id, location_id, physical, held, reserved, revision)
            VALUES (receipt.id, op.location_id, 0, 0, 0, 0);
        physical_change := op.quantity;
        held_change := op.quantity;
    ELSIF op.kind IN ('adjust_out', 'write_off', 'transfer') THEN
        physical_change := -op.quantity;
        IF op.from_hold THEN
            IF op.kind = 'transfer' THEN
                RAISE EXCEPTION 'Transfer cannot move held units' USING ERRCODE = '23514';
            END IF;
            held_change := -op.quantity;
        END IF;
    ELSIF op.kind = 'hold' THEN
        SELECT * INTO STRICT balance FROM public.inventory_balance
            WHERE receipt_id = receipt.id AND location_id = op.location_id;
        PERFORM public.inventory_quality_reservations(lot.id, balance.id, true);
        held_change := op.quantity;
    ELSIF op.kind = 'release_hold' THEN
        held_change := -op.quantity;
    END IF;

    IF op.kind = 'transfer' THEN
        INSERT INTO public.inventory_balance(receipt_id, location_id, physical, held, reserved, revision)
            VALUES (receipt.id, op.destination_id, 0, 0, 0, 0)
            ON CONFLICT (receipt_id, location_id) DO NOTHING;
    END IF;
    FOR balance IN SELECT * FROM public.inventory_balance
        WHERE receipt_id = receipt.id AND location_id IN (op.location_id, op.destination_id)
        ORDER BY location_id FOR UPDATE
    LOOP
        IF balance.location_id = op.destination_id THEN
            UPDATE public.inventory_balance SET physical = physical + op.quantity, held = held + op.quantity,
                revision = revision + 1
                WHERE id = balance.id RETURNING * INTO balance;
            INSERT INTO public.inventory_movement(id, created_at, operation_id, balance_id, sequence,
                physical_delta, held_delta, physical_after, held_after, reserved_after)
                VALUES (gen_random_uuid(), statement_timestamp(), op.id, balance.id, balance.revision,
                    op.quantity, op.quantity, balance.physical, balance.held, balance.reserved);
        ELSE
            UPDATE public.inventory_balance SET physical = physical + physical_change, held = held + held_change,
                revision = revision + 1 WHERE id = balance.id RETURNING * INTO balance;
            INSERT INTO public.inventory_movement(id, created_at, operation_id, balance_id, sequence,
                physical_delta, held_delta, physical_after, held_after, reserved_after)
                VALUES (gen_random_uuid(), statement_timestamp(), op.id, balance.id, balance.revision,
                    physical_change, held_change, balance.physical, balance.held, balance.reserved);
        END IF;
    END LOOP;
    IF (SELECT count(*) FROM public.inventory_movement WHERE operation_id = op.id)
        <> (CASE WHEN op.kind = 'transfer' THEN 2 ELSE 1 END) THEN
        RAISE EXCEPTION 'Source balance is missing' USING ERRCODE = '23514';
    END IF;
    UPDATE public.inventory_batch SET revision = revision + 1 WHERE id = lot.id;
END
$$;
