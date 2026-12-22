CREATE FUNCTION public.inventory_reservation_command(
    staff_id uuid, action text, command_key text, fingerprint text, notes text,
    site uuid, target uuid, expected bigint, requested jsonb, wait_ms integer
) RETURNS TABLE (operation_id uuid, created boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor_role text;
    previous public.inventory_operation%ROWTYPE;
    policy public.inventory_reservationpolicy%ROWTYPE;
    res public.inventory_reservation%ROWTYPE;
    now_at timestamptz;
    new_deadline timestamptz;
    hard_deadline timestamptz;
    effective text;
    sku_ids uuid[];
    targets uuid[];
    reclaim uuid;
    item record;
    candidate record;
    needed bigint;
    taken bigint;
    line uuid;
    allocation uuid;
    op uuid := gen_random_uuid();
    rank_in_line integer;
    allocation_count integer := 0;
BEGIN
    IF action IS NULL OR action NOT IN ('reserve', 'extend', 'cancel', 'consume')
        OR wait_ms IS NULL OR wait_ms NOT BETWEEN 1 AND 5000
        OR command_key IS NULL OR length(command_key) NOT BETWEEN 1 AND 100
        OR fingerprint IS NULL OR length(fingerprint) <> 64
        OR notes IS NULL OR length(btrim(notes)) NOT BETWEEN 1 AND 250 THEN
        RAISE EXCEPTION 'Invalid reservation command' USING ERRCODE = '23514';
    END IF;
    PERFORM set_config('lock_timeout', wait_ms || 'ms', true);
    SELECT role INTO actor_role FROM public.staff_staffidentity
        WHERE id = staff_id AND enabled AND totp_nonce IS NOT NULL FOR UPDATE;
    IF actor_role IS NULL OR actor_role NOT IN ('owner', 'manager')
        OR (action = 'consume' AND actor_role <> 'owner') THEN
        RAISE EXCEPTION 'Reservation authority required' USING ERRCODE = '42501';
    END IF;
    PERFORM public.inventory_reservation_lock();

    IF action <> 'reserve' THEN
        SELECT * INTO res FROM public.inventory_reservation WHERE id = target;
        site := res.location_id;
    END IF;
    IF site IS NULL OR NOT EXISTS (SELECT 1 FROM public.inventory_location WHERE id = site)
        OR (actor_role <> 'owner' AND NOT EXISTS (
            SELECT 1 FROM public.inventory_locationgrant g WHERE g.staff_id = inventory_reservation_command.staff_id
                AND g.location_id = site
        )) THEN
        RAISE EXCEPTION 'Reservation outside scope' USING ERRCODE = 'P0002';
    END IF;
    SELECT * INTO previous FROM public.inventory_operation WHERE actor_id = staff_id AND key = command_key;
    IF FOUND THEN
        IF previous.location_id IS DISTINCT FROM site OR previous.request_hash <> fingerprint
            OR previous.kind <> action OR previous.reservation_id IS NULL
            OR (action <> 'reserve' AND previous.reservation_id IS DISTINCT FROM target) THEN
            RAISE EXCEPTION 'Conflicting reservation request' USING ERRCODE = '23514';
        END IF;
        RETURN QUERY SELECT previous.id, false;
        RETURN;
    END IF;

    SELECT * INTO policy FROM public.inventory_reservationpolicy WHERE location_id = site;
    IF action = 'reserve' THEN
        IF policy.location_id IS NULL OR NOT policy.allow_reserve OR requested IS NULL
            OR jsonb_typeof(requested) IS DISTINCT FROM 'array' THEN
            RAISE EXCEPTION 'No enabled development reservation policy' USING ERRCODE = '23514';
        END IF;
        IF jsonb_array_length(requested) NOT BETWEEN 1 AND policy.max_lines THEN
            RAISE EXCEPTION 'Reservation line limit' USING ERRCODE = '23514';
        END IF;
        SELECT array_agg(DISTINCT variant_id) INTO sku_ids
            FROM jsonb_to_recordset(requested) AS data(variant_id uuid, quantity integer);
        IF cardinality(sku_ids) <> jsonb_array_length(requested) OR EXISTS (
            SELECT 1 FROM jsonb_to_recordset(requested) AS data(variant_id uuid, quantity integer)
            WHERE variant_id IS NULL OR quantity IS NULL OR quantity NOT BETWEEN 1 AND policy.max_units
        ) OR (SELECT sum(quantity) FROM jsonb_to_recordset(requested) AS data(quantity integer)) > policy.max_units THEN
            RAISE EXCEPTION 'Invalid reservation quantities or duplicate SKU' USING ERRCODE = '23514';
        END IF;
        -- Reclaim expired capacity at the selected site, including slots used by unrelated SKUs.
        SELECT array_agg(active.id) INTO targets FROM public.inventory_reservation active
            WHERE active.state = 'active' AND active.location_id = site;
        PERFORM public.inventory_lock_reservation_rows(ARRAY[site], sku_ids, targets);
        now_at := clock_timestamp();
        IF policy.valid_until <= now_at THEN
            RAISE EXCEPTION 'Reservation policy expired' USING ERRCODE = '23514';
        END IF;
        FOR reclaim IN SELECT unnest(targets) ORDER BY 1
        LOOP
            PERFORM public.inventory_reclaim_reservation(reclaim, now_at);
        END LOOP;
        IF (SELECT count(*) FROM public.inventory_reservation WHERE location_id = site AND state = 'active')
            >= policy.max_active THEN
            RAISE EXCEPTION 'Active reservation limit' USING ERRCODE = '23514';
        END IF;
        target := gen_random_uuid();
        hard_deadline := least(policy.valid_until, now_at + make_interval(secs => policy.hard_lifetime_seconds));
        INSERT INTO public.inventory_reservation(
            id, created_at, location_id, created_by_id, state, revision, expires_at,
            hard_expires_at, extension_count, watermark
        ) VALUES (
            target, now_at, site, staff_id, 'active', 1,
            least(hard_deadline, now_at + make_interval(secs => policy.ttl_seconds)), hard_deadline,
            0, COALESCE((SELECT max(id) FROM public.inventory_eligibilitystop), 0)
        );
        INSERT INTO public.inventory_operation(
            id, created_at, actor_id, reservation_id, kind, location_id, quantity, from_hold,
            reason, evidence_reference, policy_reference, key, request_hash
        ) VALUES (op, now_at, staff_id, target, action, site, 0, false, notes, '', '', command_key, fingerprint);
        FOR item IN SELECT * FROM jsonb_to_recordset(requested) AS data(variant_id uuid, quantity integer)
            ORDER BY variant_id
        LOOP
            line := gen_random_uuid();
            needed := item.quantity;
            rank_in_line := 0;
            INSERT INTO public.inventory_reservationline(id, created_at, reservation_id, variant_id, quantity)
                VALUES (line, now_at, target, item.variant_id, needed);
            FOR candidate IN SELECT stock.* FROM public.inventory_reservable_stock(now_at) stock
                WHERE stock.variant_id = item.variant_id AND stock.location_id = site AND stock.free > 0
                ORDER BY stock.expiry_at, stock.first_received_at, stock.batch_id,
                    stock.receipt_at, stock.receipt_id, stock.balance_id
            LOOP
                taken := least(needed, candidate.free);
                allocation := gen_random_uuid();
                rank_in_line := rank_in_line + 1;
                allocation_count := allocation_count + 1;
                IF allocation_count > policy.max_allocations THEN
                    RAISE EXCEPTION 'Reservation allocation limit' USING ERRCODE = '23514';
                END IF;
                INSERT INTO public.inventory_allocation(
                    id, created_at, line_id, balance_id, version_id, quantity, rank,
                    expiry_cutoff, minimum_remaining_seconds
                ) VALUES (
                    allocation, now_at, line, candidate.balance_id, candidate.version_id, taken, rank_in_line,
                    candidate.expiry_at, policy.minimum_remaining_seconds
                );
                PERFORM public.inventory_reservation_leg(op, allocation, 0, taken);
                hard_deadline := least(hard_deadline, candidate.approval_until,
                    candidate.expiry_at - make_interval(secs => policy.minimum_remaining_seconds));
                needed := needed - taken;
                EXIT WHEN needed = 0;
            END LOOP;
            IF needed <> 0 THEN
                RAISE EXCEPTION 'Insufficient eligible stock' USING ERRCODE = '23514';
            END IF;
        END LOOP;
        UPDATE public.inventory_reservation SET hard_expires_at = hard_deadline,
            expires_at = least(hard_deadline, now_at + make_interval(secs => policy.ttl_seconds))
            WHERE id = target;
        UPDATE public.inventory_batch SET revision = revision + 1 WHERE id IN (
            SELECT r.batch_id FROM public.inventory_allocation a
            JOIN public.inventory_reservationline rl ON rl.id = a.line_id
            JOIN public.inventory_balance b ON b.id = a.balance_id
            JOIN public.inventory_receipt r ON r.id = b.receipt_id WHERE rl.reservation_id = target
        );
        INSERT INTO public.inventory_posted(operation_id) VALUES (op);
        PERFORM public.inventory_assert_reservation_projection(target);
    ELSE
        PERFORM public.inventory_lock_reservation_rows(ARRAY[site], ARRAY[]::uuid[], ARRAY[target]);
        now_at := clock_timestamp();
        SELECT effective_state INTO effective
            FROM public.inventory_effective_reservations(now_at, site, target);
        IF effective IS DISTINCT FROM 'active' OR res.revision IS DISTINCT FROM expected THEN
            RAISE EXCEPTION 'Reservation is no longer active or revision changed' USING ERRCODE = '23514';
        END IF;
        IF action IN ('extend', 'consume') AND (
            policy.location_id IS NULL OR NOT policy.allow_reserve
            OR (action = 'consume' AND NOT policy.allow_consume)
        ) THEN
            RAISE EXCEPTION 'Reservation action policy closed' USING ERRCODE = '42501';
        END IF;
        IF action = 'extend' THEN
            new_deadline := least(res.hard_expires_at, now_at + make_interval(secs => policy.ttl_seconds));
            IF res.extension_count >= policy.max_extensions OR new_deadline <= res.expires_at THEN
                RAISE EXCEPTION 'Reservation extension limit' USING ERRCODE = '23514';
            END IF;
            UPDATE public.inventory_reservation SET expires_at = new_deadline,
                extension_count = extension_count + 1, revision = revision + 1 WHERE id = target;
            INSERT INTO public.inventory_operation(
                id, created_at, actor_id, reservation_id, kind, location_id, quantity, from_hold,
                reason, evidence_reference, policy_reference, key, request_hash
            ) VALUES (op, now_at, staff_id, target, action, site, 0, false, notes, '', '', command_key, fingerprint);
            INSERT INTO public.inventory_posted(operation_id) VALUES (op);
        ELSE
            op := public.inventory_finish_reservation(target, action, staff_id, command_key, fingerprint, notes, now_at);
        END IF;
    END IF;
    RETURN QUERY SELECT op, true;
END
$$;

REVOKE ALL ON FUNCTION public.inventory_reservation_lock() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_stop_lock() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_eligibility_stop() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_reservable_stock(timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_effective_reservations(timestamptz, uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_lock_reservation_rows(uuid[], uuid[], uuid[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_reservation_leg(uuid, uuid, bigint, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_assert_reservation_projection(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_finish_reservation(uuid, text, uuid, text, text, text, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_reclaim_reservation(uuid, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_quality_reservations(uuid, bigint, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_cleanup_reservations(integer, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.inventory_reservation_command(uuid, text, text, text, text, uuid, uuid, bigint, jsonb, integer) FROM PUBLIC;
