-- These helpers run under the authenticated posting entry points. Relations are qualified throughout.
CREATE FUNCTION public.inventory_reservation_lock() RETURNS void
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    SELECT pg_advisory_xact_lock(597813992763481172)
$$;

CREATE FUNCTION public.inventory_stop_lock() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM public.inventory_reservation_lock();
    RETURN NULL;
END
$$;

CREATE FUNCTION public.inventory_eligibility_stop() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    CASE TG_TABLE_NAME
    WHEN 'catalog_product' THEN
        INSERT INTO public.inventory_eligibilitystop(product_id, reason, created_at)
            VALUES (NEW.id, 'catalog_changed', clock_timestamp());
    WHEN 'catalog_category' THEN
        INSERT INTO public.inventory_eligibilitystop(product_id, reason, created_at)
            SELECT product_id, 'category_withdrawn', clock_timestamp()
            FROM public.catalog_productcategory WHERE category_id = NEW.id;
    WHEN 'food_profiles_foodprofileversion' THEN
        INSERT INTO public.inventory_eligibilitystop(version_id, reason, created_at)
            VALUES (NEW.id, 'approval_changed', clock_timestamp());
    WHEN 'inventory_batch' THEN
        INSERT INTO public.inventory_eligibilitystop(batch_id, reason, created_at)
            VALUES (NEW.id, 'quarantine', clock_timestamp());
    WHEN 'inventory_reservationpolicy' THEN
        INSERT INTO public.inventory_eligibilitystop(location_id, reason, created_at)
            VALUES (OLD.location_id, 'policy_changed', clock_timestamp());
    WHEN 'inventory_location' THEN
        INSERT INTO public.inventory_eligibilitystop(location_id, reason, created_at)
            VALUES (NEW.id, 'location_changed', clock_timestamp());
    END CASE;
    RETURN NULL;
END
$$;

CREATE TRIGGER inventory_stop_product_lock BEFORE UPDATE ON public.catalog_product
    FOR EACH STATEMENT EXECUTE FUNCTION public.inventory_stop_lock();
CREATE TRIGGER inventory_stop_category_lock BEFORE UPDATE ON public.catalog_category
    FOR EACH STATEMENT EXECUTE FUNCTION public.inventory_stop_lock();
CREATE TRIGGER inventory_stop_approval_lock BEFORE UPDATE ON public.food_profiles_foodprofileversion
    FOR EACH STATEMENT EXECUTE FUNCTION public.inventory_stop_lock();
CREATE TRIGGER inventory_stop_location_lock BEFORE UPDATE ON public.inventory_location
    FOR EACH STATEMENT EXECUTE FUNCTION public.inventory_stop_lock();
CREATE TRIGGER inventory_stop_policy_lock BEFORE UPDATE OR DELETE ON public.inventory_reservationpolicy
    FOR EACH STATEMENT EXECUTE FUNCTION public.inventory_stop_lock();

CREATE TRIGGER inventory_stop_product AFTER UPDATE ON public.catalog_product
FOR EACH ROW WHEN (OLD.status = 'published' AND
    (OLD.status, OLD.food_profile_version_id, OLD.food_scope_revision)
        IS DISTINCT FROM (NEW.status, NEW.food_profile_version_id, NEW.food_scope_revision))
EXECUTE FUNCTION public.inventory_eligibility_stop();
CREATE TRIGGER inventory_stop_category AFTER UPDATE ON public.catalog_category
FOR EACH ROW WHEN (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL)
EXECUTE FUNCTION public.inventory_eligibility_stop();
CREATE TRIGGER inventory_stop_approval AFTER UPDATE ON public.food_profiles_foodprofileversion
FOR EACH ROW WHEN (OLD.state = 'approved' AND
    (OLD.state, OLD.valid_until) IS DISTINCT FROM (NEW.state, NEW.valid_until))
EXECUTE FUNCTION public.inventory_eligibility_stop();
CREATE TRIGGER inventory_stop_batch AFTER UPDATE ON public.inventory_batch
FOR EACH ROW WHEN (NOT OLD.quarantined AND NEW.quarantined)
EXECUTE FUNCTION public.inventory_eligibility_stop();
CREATE TRIGGER inventory_stop_location AFTER UPDATE ON public.inventory_location
FOR EACH ROW WHEN (OLD.active AND
    (OLD.active, OLD.storage_policy_reference, OLD.timezone)
        IS DISTINCT FROM (NEW.active, NEW.storage_policy_reference, NEW.timezone))
EXECUTE FUNCTION public.inventory_eligibility_stop();
CREATE TRIGGER inventory_stop_policy AFTER UPDATE OR DELETE ON public.inventory_reservationpolicy
FOR EACH ROW EXECUTE FUNCTION public.inventory_eligibility_stop();

CREATE TRIGGER inventory_stop_immutable BEFORE UPDATE OR DELETE ON public.inventory_eligibilitystop
    FOR EACH ROW EXECUTE FUNCTION public.inventory_immutable();
CREATE TRIGGER inventory_reservation_line_immutable BEFORE UPDATE OR DELETE ON public.inventory_reservationline
    FOR EACH ROW EXECUTE FUNCTION public.inventory_immutable();
CREATE TRIGGER inventory_allocation_immutable BEFORE UPDATE OR DELETE ON public.inventory_allocation
    FOR EACH ROW EXECUTE FUNCTION public.inventory_immutable();

-- Shared allocation and consumption predicate. Synthetic approval is mandatory at the SQL boundary.
CREATE FUNCTION public.inventory_reservable_stock(at_time timestamptz)
RETURNS TABLE (
    balance_id bigint, location_id uuid, variant_id uuid, batch_id uuid, product_id uuid,
    version_id uuid, approval_until timestamptz, expiry_at timestamptz, first_received_at timestamptz,
    receipt_at timestamptz, receipt_id uuid, free bigint
)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT b.id, b.location_id, sku.id, lot.id, p.id, v.id, v.valid_until,
           lot.expiry_at, first_receipt.created_at, r.created_at, r.id,
           b.physical-b.held-b.reserved
    FROM public.inventory_balance b
    JOIN public.inventory_receipt r ON r.id = b.receipt_id
    JOIN public.inventory_batch lot ON lot.id = r.batch_id
    JOIN public.inventory_location loc ON loc.id = b.location_id
    JOIN public.inventory_reservationpolicy policy ON policy.location_id = loc.id
    JOIN public.catalog_productvariant sku ON sku.id = lot.variant_id
    JOIN public.catalog_product p ON p.id = sku.product_id
    JOIN public.food_profiles_variantlabel l ON l.id = lot.label_id AND l.variant_id = sku.id
    JOIN public.food_profiles_foodprofileversion v ON v.id = l.version_id AND v.id = p.food_profile_version_id
    CROSS JOIN LATERAL (
        SELECT rr.created_at FROM public.inventory_receipt rr
        WHERE rr.batch_id = lot.id ORDER BY rr.created_at, rr.id LIMIT 1
    ) first_receipt
    WHERE loc.active AND loc.storage_policy_reference = policy.storage_policy_reference
        AND policy.valid_until > at_time AND lot.synthetic AND NOT lot.quarantined
        AND lot.expiry_at > at_time + make_interval(secs => policy.minimum_remaining_seconds)
        AND lot.provenance_reference <> '' AND lot.date_policy_reference <> '' AND lot.marked_date <> ''
        AND sku.archived_at IS NULL AND p.status = 'published' AND v.profile_id = p.id
        AND v.synthetic AND v.state = 'approved' AND v.valid_until > at_time
        AND v.checklist = 'IN-retail-2026-12-v1'
        AND v.reviewed_scope_revision = p.food_scope_revision
        AND EXISTS (
            SELECT 1 FROM public.catalog_productcategory pc
            JOIN public.catalog_category c ON c.id = pc.category_id
            WHERE pc.product_id = p.id AND c.archived_at IS NULL
        )
        AND EXISTS (
            SELECT 1 FROM public.catalog_productmedia pm WHERE pm.product_id = p.id
                AND pm.archived_at IS NULL AND pm.variant_id IS NULL AND pm.is_primary
        )
        AND NOT EXISTS (
            SELECT 1 FROM public.catalog_productvariant active_sku
            WHERE active_sku.product_id = p.id AND active_sku.archived_at IS NULL
                AND NOT EXISTS (
                    SELECT 1 FROM public.food_profiles_variantlabel covered
                    LEFT JOIN public.catalog_productmedia panel ON panel.id = covered.panel_id
                    WHERE covered.version_id = v.id AND covered.variant_id = active_sku.id
                    AND (covered.panel_id IS NULL OR
                        (panel.archived_at IS NULL AND panel.variant_id = active_sku.id))
                )
        )
$$;

CREATE FUNCTION public.inventory_effective_reservations(at_time timestamptz, site uuid, target uuid DEFAULT NULL)
RETURNS TABLE (reservation_id uuid, effective_state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT res.id, CASE
        WHEN res.state <> 'active' THEN res.state
        WHEN EXISTS (
            SELECT 1 FROM public.inventory_reservationline rl
            JOIN public.inventory_allocation a ON a.line_id = rl.id
            JOIN public.inventory_balance b ON b.id = a.balance_id
            JOIN public.inventory_receipt rr ON rr.id = b.receipt_id
            JOIN public.catalog_productvariant sku ON sku.id = rl.variant_id
            WHERE rl.reservation_id = res.id AND EXISTS (
                SELECT 1 FROM public.inventory_eligibilitystop s WHERE s.id > res.watermark
                    AND (s.product_id = sku.product_id OR s.version_id = a.version_id
                      OR s.batch_id = rr.batch_id OR s.balance_id = a.balance_id
                      OR s.location_id = res.location_id)
            )
        ) THEN 'invalidated'
        WHEN res.expires_at <= at_time THEN 'expired'
        WHEN EXISTS (
            SELECT 1 FROM public.inventory_reservationline rl
            JOIN public.inventory_allocation a ON a.line_id = rl.id
            WHERE rl.reservation_id = res.id AND NOT EXISTS (
                SELECT 1 FROM public.inventory_reservable_stock(at_time) stock
                WHERE stock.balance_id = a.balance_id AND stock.version_id = a.version_id
            )
        ) THEN 'invalidated'
        ELSE 'active' END
    FROM public.inventory_reservation res
    WHERE (site IS NULL OR res.location_id = site) AND (target IS NULL OR res.id = target)
$$;

-- The lock set covers all allocations of affected reservations, including other SKUs.
-- The advisory lock precedes discovery and is shared by all legitimate stock/eligibility writers.
CREATE FUNCTION public.inventory_lock_reservation_rows(sites uuid[], variants uuid[], reservations uuid[])
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    sku_ids uuid[];
    lot_ids uuid[];
    balance_ids bigint[];
BEGIN
    SELECT array_agg(DISTINCT sku) INTO sku_ids FROM (
        SELECT unnest(variants) AS sku UNION
        SELECT variant_id FROM public.inventory_reservationline WHERE reservation_id = ANY(reservations)
    ) known;
    SELECT array_agg(DISTINCT lot.id), array_agg(b.id) INTO lot_ids, balance_ids
        FROM public.inventory_balance b
        JOIN public.inventory_receipt r ON r.id = b.receipt_id
        JOIN public.inventory_batch lot ON lot.id = r.batch_id
        WHERE b.location_id = ANY(sites) AND lot.variant_id = ANY(sku_ids) AND b.physical > 0;
    PERFORM 1 FROM public.catalog_product WHERE id IN (
        SELECT product_id FROM public.catalog_productvariant WHERE id = ANY(sku_ids)
    ) ORDER BY id FOR UPDATE;
    PERFORM 1 FROM public.inventory_location WHERE id = ANY(sites) ORDER BY id FOR UPDATE;
    PERFORM 1 FROM public.inventory_scope WHERE location_id = ANY(sites) AND variant_id = ANY(sku_ids)
        ORDER BY location_id, variant_id FOR UPDATE;
    PERFORM 1 FROM public.inventory_batch WHERE id = ANY(lot_ids) ORDER BY id FOR UPDATE;
    PERFORM 1 FROM public.inventory_reservation WHERE id = ANY(reservations) ORDER BY id FOR UPDATE;
    PERFORM 1 FROM public.inventory_balance WHERE id = ANY(balance_ids) ORDER BY location_id, id FOR UPDATE;
END
$$;

CREATE FUNCTION public.inventory_reservation_leg(op uuid, allocation uuid, physical_change bigint, reserved_change bigint)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    balance public.inventory_balance%ROWTYPE;
BEGIN
    UPDATE public.inventory_balance SET physical = physical + physical_change,
        reserved = reserved + reserved_change, revision = revision + 1
        WHERE id = (SELECT balance_id FROM public.inventory_allocation WHERE id = allocation)
        RETURNING * INTO STRICT balance;
    INSERT INTO public.inventory_movement(
        id, created_at, operation_id, balance_id, sequence, physical_delta, held_delta,
        reserved_delta, physical_after, held_after, reserved_after, allocation_id
    ) VALUES (
        gen_random_uuid(), clock_timestamp(), op, balance.id, balance.revision, physical_change, 0,
        reserved_change, balance.physical, balance.held, balance.reserved, allocation
    );
END
$$;

CREATE FUNCTION public.inventory_assert_reservation_projection(target uuid) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.inventory_reservationline WHERE reservation_id = target)
        OR EXISTS (
            SELECT 1 FROM public.inventory_reservationline rl
            LEFT JOIN public.inventory_allocation a ON a.line_id = rl.id
            WHERE rl.reservation_id = target
            GROUP BY rl.id HAVING COALESCE(sum(a.quantity), 0) <> rl.quantity
        ) OR EXISTS (
            SELECT 1 FROM public.inventory_allocation a
            JOIN public.inventory_reservationline rl ON rl.id = a.line_id
            JOIN public.inventory_reservation res ON res.id = rl.reservation_id
            JOIN public.inventory_balance b ON b.id = a.balance_id
            JOIN public.inventory_receipt r ON r.id = b.receipt_id
            JOIN public.inventory_batch lot ON lot.id = r.batch_id
            WHERE res.id = target AND (
                rl.variant_id <> lot.variant_id OR res.location_id <> b.location_id OR
                b.reserved <> COALESCE((
                    SELECT sum(outstanding.quantity) FROM public.inventory_allocation outstanding
                    JOIN public.inventory_reservationline ol ON ol.id = outstanding.line_id
                    JOIN public.inventory_reservation parent ON parent.id = ol.reservation_id
                    WHERE outstanding.balance_id = b.id AND parent.state = 'active'
                ), 0)
            )
        ) THEN
        RAISE EXCEPTION 'Reservation does not reconcile' USING ERRCODE = '23514';
    END IF;
END
$$;

CREATE FUNCTION public.inventory_finish_reservation(
    target uuid, action text, actor uuid, command_key text, fingerprint text, notes text, decided_at timestamptz
) RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    res public.inventory_reservation%ROWTYPE;
    leg record;
    op uuid := gen_random_uuid();
    outcome text;
BEGIN
    SELECT * INTO STRICT res FROM public.inventory_reservation WHERE id = target FOR UPDATE;
    IF res.state <> 'active' THEN RETURN NULL; END IF;
    outcome := CASE action WHEN 'cancel' THEN 'cancelled' WHEN 'expire' THEN 'expired'
        WHEN 'invalidate' THEN 'invalidated' WHEN 'consume' THEN 'consumed' END;
    IF outcome IS NULL THEN
        RAISE EXCEPTION 'Invalid reservation action' USING ERRCODE = '23514';
    END IF;
    INSERT INTO public.inventory_operation(
        id, created_at, actor_id, reservation_id, kind, location_id, quantity, from_hold,
        reason, evidence_reference, policy_reference, key, request_hash
    ) VALUES (
        op, decided_at, actor, target, action, res.location_id, 0, false,
        notes, '', '', command_key, fingerprint
    );
    FOR leg IN SELECT a.id, a.quantity FROM public.inventory_allocation a
        JOIN public.inventory_reservationline rl ON a.line_id = rl.id
        WHERE rl.reservation_id = target ORDER BY a.balance_id
    LOOP
        PERFORM public.inventory_reservation_leg(
            op, leg.id, CASE WHEN action = 'consume' THEN -leg.quantity ELSE 0 END, -leg.quantity
        );
    END LOOP;
    UPDATE public.inventory_batch SET revision = revision + 1 WHERE id IN (
        SELECT receipt.batch_id FROM public.inventory_allocation a
        JOIN public.inventory_reservationline rl ON rl.id = a.line_id
        JOIN public.inventory_balance b ON b.id = a.balance_id
        JOIN public.inventory_receipt receipt ON receipt.id = b.receipt_id
        WHERE rl.reservation_id = target
    );
    UPDATE public.inventory_reservation SET state = outcome, terminal_at = decided_at,
        revision = revision + 1 WHERE id = target;
    INSERT INTO public.inventory_posted(operation_id) VALUES (op);
    PERFORM public.inventory_assert_reservation_projection(target);
    RETURN op;
END
$$;

CREATE FUNCTION public.inventory_reclaim_reservation(target uuid, decided_at timestamptz)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    action text;
BEGIN
    SELECT CASE effective_state WHEN 'expired' THEN 'expire' WHEN 'invalidated' THEN 'invalidate' END
        INTO action FROM public.inventory_effective_reservations(decided_at, NULL, target);
    IF action IS NULL THEN RETURN false; END IF;
    RETURN public.inventory_finish_reservation(target, action, NULL, target::text, '',
        'Reservation eligibility or deadline ended', decided_at) IS NOT NULL;
END
$$;

-- A safety stop may act on a whole batch even if the requesting staff member can only see one site.
-- The caller has already checked its Stage 4A posting authority and holds the catalog lock.
CREATE FUNCTION public.inventory_quality_reservations(lot uuid, source_balance bigint, consume_release boolean)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    targets uuid[];
    sites uuid[];
    target uuid;
BEGIN
    IF source_balance IS NOT NULL THEN
        INSERT INTO public.inventory_eligibilitystop(balance_id, reason, created_at)
            VALUES (source_balance, 'quality_hold', clock_timestamp());
    END IF;
    IF NOT consume_release THEN RETURN; END IF;
    SELECT array_agg(DISTINCT res.id), array_agg(DISTINCT res.location_id) INTO targets, sites
        FROM public.inventory_reservation res
        JOIN public.inventory_reservationline rl ON rl.reservation_id = res.id
        JOIN public.inventory_allocation a ON a.line_id = rl.id
        JOIN public.inventory_balance b ON b.id = a.balance_id
        JOIN public.inventory_receipt r ON r.id = b.receipt_id
        WHERE res.state = 'active' AND r.batch_id = lot
          AND (source_balance IS NULL OR b.id = source_balance);
    PERFORM public.inventory_lock_reservation_rows(sites, ARRAY[]::uuid[], targets);
    FOR target IN SELECT unnest(targets) ORDER BY 1
    LOOP
        PERFORM public.inventory_reclaim_reservation(target, clock_timestamp());
    END LOOP;
END
$$;

CREATE FUNCTION public.inventory_cleanup_reservations(batch_size integer, wait_ms integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    targets uuid[];
    sites uuid[];
    target uuid;
    changed integer := 0;
    scan_at timestamptz;
BEGIN
    IF batch_size IS NULL OR batch_size NOT BETWEEN 1 AND 100 OR wait_ms IS NULL OR wait_ms NOT BETWEEN 1 AND 5000 THEN
        RAISE EXCEPTION 'Invalid cleanup limits' USING ERRCODE = '23514';
    END IF;
    PERFORM set_config('lock_timeout', wait_ms || 'ms', true);
    PERFORM public.inventory_reservation_lock();
    scan_at := clock_timestamp();
    SELECT array_agg(q.id), array_agg(DISTINCT q.location_id) INTO targets, sites FROM (
        SELECT res.id, res.location_id FROM public.inventory_reservation res
        CROSS JOIN LATERAL public.inventory_effective_reservations(scan_at, res.location_id, res.id) effective
        WHERE res.state = 'active' AND effective.effective_state IN ('expired', 'invalidated')
        ORDER BY res.expires_at, res.id LIMIT batch_size
    ) q;
    PERFORM public.inventory_lock_reservation_rows(sites, ARRAY[]::uuid[], targets);
    FOR target IN SELECT unnest(targets) ORDER BY 1
    LOOP
        IF public.inventory_reclaim_reservation(target, clock_timestamp()) THEN
            changed := changed + 1;
        END IF;
    END LOOP;
    RETURN changed;
END
$$;
