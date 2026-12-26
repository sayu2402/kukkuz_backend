CREATE FUNCTION public.inventory_quote_availability(site uuid, at_time timestamptz, lines jsonb)
RETURNS timestamptz LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
    WITH requested AS (
        SELECT sku_id, quantity FROM jsonb_to_recordset(lines) AS line(sku_id uuid, quantity integer)
    ), policy AS (
        SELECT p.* FROM public.inventory_reservationpolicy p
        WHERE p.location_id = site AND p.allow_reserve AND p.valid_until > at_time
          AND (SELECT count(*) FROM public.inventory_reservation r
               WHERE r.location_id=site AND r.state='active') < p.max_active
          AND (SELECT count(*) FROM requested) BETWEEN 1 AND p.max_lines
          AND (SELECT sum(quantity) FROM requested) <= p.max_units
          AND NOT EXISTS (SELECT 1 FROM requested WHERE quantity NOT BETWEEN 1 AND 1000
              OR sku_id IS NULL)
          AND (SELECT count(*) FROM requested)=(SELECT count(DISTINCT sku_id) FROM requested)
    ), ranked AS (
        SELECT s.variant_id, q.quantity, s.free, s.approval_until,
               s.expiry_at-make_interval(secs=>p.minimum_remaining_seconds) AS usable_until,
               sum(s.free) OVER (
                   PARTITION BY s.variant_id ORDER BY s.expiry_at,s.first_received_at,
                       s.batch_id,s.receipt_at,s.receipt_id,s.balance_id
                   ROWS UNBOUNDED PRECEDING
               ) AS running
        FROM policy p CROSS JOIN public.inventory_reservable_stock(at_time) s
        JOIN requested q ON q.sku_id=s.variant_id
        WHERE s.location_id=site AND s.free>0
    ), used AS (
        SELECT * FROM ranked WHERE running-free < quantity
    )
    SELECT least(p.valid_until,(SELECT min(least(approval_until,usable_until)) FROM used))
    FROM policy p
    WHERE (SELECT count(*) FROM used) <= p.max_allocations
      AND NOT EXISTS (
          SELECT 1 FROM requested q
          WHERE NOT EXISTS (SELECT 1 FROM used WHERE variant_id=q.sku_id AND running>=q.quantity)
      );
$$;
REVOKE ALL ON FUNCTION public.inventory_quote_availability(uuid,timestamptz,jsonb) FROM PUBLIC;

CREATE TRIGGER commerce_quote_snapshot_immutable BEFORE UPDATE
ON public.commerce_quotesnapshot FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_quote_line_immutable BEFORE UPDATE
ON public.commerce_quoteline FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();

CREATE FUNCTION public.commerce_validate_quote_totals() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    target uuid;
BEGIN
    IF TG_TABLE_NAME='commerce_quotesnapshot' THEN
        target := NEW.id;
    ELSE
        target := NEW.quote_id;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.commerce_quotesnapshot q
        JOIN public.commerce_quoteline l ON l.quote_id=q.id
        WHERE q.id=target
        GROUP BY q.id
        HAVING count(*) BETWEEN 1 AND 100 AND sum(l.quantity)<=10000
            AND sum(l.subtotal_minor)=q.subtotal_minor
            AND sum(l.discount_minor)=q.discount_minor AND sum(l.net_minor)=q.net_minor
    ) THEN
        RAISE EXCEPTION 'Quote totals do not reconcile' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION public.commerce_validate_quote_totals() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER commerce_quote_header_reconciles AFTER INSERT
ON public.commerce_quotesnapshot DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.commerce_validate_quote_totals();
CREATE CONSTRAINT TRIGGER commerce_quote_lines_reconcile AFTER INSERT
ON public.commerce_quoteline DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.commerce_validate_quote_totals();

CREATE FUNCTION public.commerce_purge_quotes() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    targets uuid[];
    deleted integer;
BEGIN
    SELECT array_agg(id) INTO targets FROM (
        SELECT id FROM public.commerce_quotesnapshot WHERE retain_until<=clock_timestamp()
        ORDER BY retain_until,id LIMIT 100 FOR UPDATE SKIP LOCKED
    ) retained;
    DELETE FROM public.commerce_quoteline WHERE quote_id=ANY(targets);
    DELETE FROM public.commerce_quotesnapshot WHERE id=ANY(targets);
    GET DIAGNOSTICS deleted = ROW_COUNT;
    RETURN deleted;
END;
$$;
REVOKE ALL ON FUNCTION public.commerce_purge_quotes() FROM PUBLIC;
