from importlib import import_module

# Reuse the frozen Stage 4B function bodies so the recall hooks do not fork posting logic.
POSTING = import_module(
    "apps.inventory.migrations.0004_reservation_posting"
).SQL_DIRECTORY

SAFETY = """
CREATE FUNCTION public.recall_matches(r public.recalls_rule, lot uuid, receipt uuid, site uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS (
   SELECT 1 FROM public.inventory_batch b
   JOIN public.catalog_productvariant v ON v.id=b.variant_id
   LEFT JOIN public.food_profiles_variantlabel l ON l.id=b.label_id
   WHERE b.id=lot
     AND (r.batch_id IS NULL OR r.batch_id=b.id)
     AND (r.variant_id IS NULL OR r.variant_id=v.id)
     AND (r.product_id IS NULL OR r.product_id=v.product_id)
     AND (r.version_id IS NULL OR r.version_id=l.version_id)
     AND (r.receipt_id IS NULL OR r.receipt_id=receipt)
     AND (r.location_id IS NULL OR r.location_id=site)
 )
$$;
CREATE FUNCTION public.recall_blocked(lot uuid, receipt uuid, site uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS (
   SELECT 1 FROM public.recalls_restriction x JOIN public.recalls_rule r ON r.id=x.rule_id
   WHERE (
     public.recall_matches(r,lot,receipt,site)
     OR EXISTS (SELECT 1 FROM public.recalls_impact i
           JOIN public.inventory_balance b ON b.id=i.balance_id
           WHERE i.restriction_id=x.rule_id AND b.receipt_id=receipt AND b.location_id=site)
   )
   AND (x.retired_id IS NULL OR NOT EXISTS (
     SELECT 1 FROM public.recalls_impact i JOIN public.inventory_balance b ON b.id=i.balance_id
     WHERE i.restriction_id=x.rule_id AND b.receipt_id=receipt AND b.location_id=site
       AND i.released_id IS NOT NULL
   ))
 )
$$;
CREATE FUNCTION public.recall_capture(target uuid, balance_target bigint DEFAULT NULL)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE row_data record; marker bigint;
BEGIN
 FOR row_data IN
   SELECT x.rule_id,b.id,b.physical FROM public.recalls_restriction x
   JOIN public.recalls_rule scope ON scope.id=x.rule_id
   CROSS JOIN public.inventory_balance b
   JOIN public.inventory_receipt rr ON rr.id=b.receipt_id
   WHERE (target IS NULL OR x.rule_id=target) AND (balance_target IS NULL OR b.id=balance_target)
     AND public.recall_matches(scope,rr.batch_id,rr.id,b.location_id)
     AND NOT EXISTS (SELECT 1 FROM public.recalls_impact i WHERE i.restriction_id=x.rule_id AND i.balance_id=b.id)
   ORDER BY x.rule_id,b.id
 LOOP
   INSERT INTO public.inventory_eligibilitystop(balance_id,reason,created_at)
      VALUES(row_data.id,'recall',clock_timestamp()) RETURNING id INTO marker;
   INSERT INTO public.recalls_impact(restriction_id,balance_id,physical_at_match,stop_id)
      VALUES(row_data.rule_id,row_data.id,row_data.physical,marker);
 END LOOP;
END
$$;
CREATE FUNCTION public.recall_capture_balance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.inventory_reservation_lock();
 PERFORM public.recall_capture(NULL,NEW.id);
 RETURN NEW;
END
$$;
CREATE TRIGGER recall_capture_intake AFTER UPDATE OF physical ON public.inventory_balance
FOR EACH ROW EXECUTE FUNCTION public.recall_capture_balance();

CREATE FUNCTION public.recall_capture_provenance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.recall_capture(NULL);
 RETURN NEW;
END
$$;
CREATE TRIGGER recall_capture_label AFTER UPDATE OF label_id ON public.inventory_batch
FOR EACH ROW WHEN (OLD.label_id IS DISTINCT FROM NEW.label_id)
EXECUTE FUNCTION public.recall_capture_provenance();

CREATE TRIGGER recall_rule_immutable BEFORE UPDATE OR DELETE ON public.recalls_rule
FOR EACH ROW EXECUTE FUNCTION public.inventory_immutable();
CREATE TRIGGER recall_event_immutable BEFORE UPDATE OR DELETE ON public.recalls_event
FOR EACH ROW EXECUTE FUNCTION public.inventory_immutable();
REVOKE ALL ON FUNCTION public.recall_matches(public.recalls_rule,uuid,uuid,uuid),
 public.recall_capture(uuid,bigint), public.recall_capture_balance(), public.recall_capture_provenance(),
 public.recall_blocked(uuid,uuid,uuid) FROM PUBLIC;
"""


def inventory_hooks():
    availability = (
        (POSTING / "reservations.sql")
        .read_text(encoding="utf-8")
        .split("CREATE FUNCTION public.inventory_reservable_stock", 1)[1]
        .split("CREATE FUNCTION public.inventory_effective_reservations", 1)[0]
    )
    availability = (
        "CREATE OR REPLACE FUNCTION public.inventory_reservable_stock" + availability
    )
    availability = availability.replace(
        "WHERE loc.active AND",
        "WHERE NOT public.recall_blocked(lot.id,r.id,b.location_id) AND loc.active AND",
    )
    posting = (
        (POSTING / "stock_posting_v4b.sql")
        .read_text(encoding="utf-8")
        .split("CREATE OR REPLACE FUNCTION public.inventory_apply_posting", 1)[1]
    )
    posting = "CREATE OR REPLACE FUNCTION public.inventory_apply_posting" + posting
    posting = posting.replace(
        "    IF op.kind IN ('release_hold', 'release_batch') THEN",
        """    IF ((op.kind IN ('transfer','release_hold') AND
            public.recall_blocked(lot.id,op.receipt_id,op.location_id))
            OR (op.kind = 'transfer' AND public.recall_blocked(lot.id,op.receipt_id,op.destination_id))
            OR (op.kind = 'transfer' AND public.recall_blocked(lot.id,op.receipt_id,op.destination_id))
            OR (op.kind = 'release_batch' AND EXISTS (
                SELECT 1 FROM public.inventory_receipt rr JOIN public.inventory_balance bb ON bb.receipt_id=rr.id
                WHERE rr.batch_id=lot.id AND bb.physical>0
                  AND public.recall_blocked(lot.id,rr.id,bb.location_id)
            ))) AND NOT (op.kind='transfer' AND EXISTS (
               SELECT 1 FROM public.recalls_event permit WHERE permit.posting_id=op.id
                  AND permit.action='controlled_transfer'
            )) THEN
        RAISE EXCEPTION 'Stock under recall containment' USING ERRCODE='23514';
    END IF;
    IF op.kind IN ('release_hold', 'release_batch') THEN""",
    )
    return availability + posting
