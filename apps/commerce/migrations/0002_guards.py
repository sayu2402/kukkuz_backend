from django.db import migrations

SQL = """
CREATE FUNCTION public.commerce_reject_history_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'Commerce history is immutable' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER commerce_policy_immutable BEFORE UPDATE OR DELETE
ON public.commerce_marketpolicy FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_approval_immutable BEFORE UPDATE OR DELETE
ON public.commerce_listingapproval FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_rules_immutable BEFORE UPDATE OR DELETE
ON public.commerce_destinationrule FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_event_immutable BEFORE UPDATE OR DELETE
ON public.commerce_event FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();

CREATE FUNCTION public.commerce_seal_rules() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.commerce_marketpolicy p
        JOIN public.commerce_market m ON m.id = p.market_id
        WHERE p.id = NEW.policy_id AND p.version = m.revision + 1
            AND m.state <> 'archived'
    ) THEN
        RAISE EXCEPTION 'Published destination rules are sealed' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER commerce_rules_sealed BEFORE INSERT ON public.commerce_destinationrule
FOR EACH ROW EXECUTE FUNCTION public.commerce_seal_rules();

CREATE FUNCTION public.commerce_guard_record() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Archive commerce records' USING ERRCODE = '23514';
    ELSIF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'draft' OR NEW.revision <> 1 THEN
            RAISE EXCEPTION 'Commerce records must start in draft' USING ERRCODE = '23514';
        END IF;
    ELSIF OLD.state = 'archived' OR NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'Invalid commerce revision' USING ERRCODE = '23514';
    END IF;

    IF TG_TABLE_NAME = 'commerce_market' THEN
        IF TG_OP = 'UPDATE' AND ROW(NEW.code, NEW.country, NEW.currency)
           IS DISTINCT FROM ROW(OLD.code, OLD.country, OLD.currency) THEN
            RAISE EXCEPTION 'Market identity is immutable' USING ERRCODE = '23514';
        END IF;
        IF NEW.policy_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM public.commerce_marketpolicy p
            WHERE p.id = NEW.policy_id AND p.market_id = NEW.id
        ) THEN
            RAISE EXCEPTION 'Policy does not belong to market' USING ERRCODE = '23514';
        END IF;
    ELSE
        IF TG_OP = 'UPDATE' AND ROW(NEW.market_id, NEW.variant_id)
           IS DISTINCT FROM ROW(OLD.market_id, OLD.variant_id) THEN
            RAISE EXCEPTION 'Listing identity is immutable' USING ERRCODE = '23514';
        END IF;
        IF NEW.approval_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM public.commerce_listingapproval a
            JOIN public.commerce_marketpolicy p ON p.id = a.policy_id
            JOIN public.food_profiles_variantlabel l ON l.id = a.label_id
            WHERE a.id = NEW.approval_id AND a.listing_id = NEW.id
                AND p.market_id = NEW.market_id AND l.variant_id = NEW.variant_id
                AND l.version_id = a.food_version_id
        ) THEN
            RAISE EXCEPTION 'Invalid listing approval binding' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER commerce_market_guard BEFORE INSERT OR UPDATE OR DELETE
ON public.commerce_market FOR EACH ROW EXECUTE FUNCTION public.commerce_guard_record();
CREATE TRIGGER commerce_listing_guard BEFORE INSERT OR UPDATE OR DELETE
ON public.commerce_listing FOR EACH ROW EXECUTE FUNCTION public.commerce_guard_record();
"""

REVERSE = """
DROP TRIGGER commerce_listing_guard ON public.commerce_listing;
DROP TRIGGER commerce_market_guard ON public.commerce_market;
DROP FUNCTION public.commerce_guard_record();
DROP TRIGGER commerce_event_immutable ON public.commerce_event;
DROP TRIGGER commerce_rules_sealed ON public.commerce_destinationrule;
DROP FUNCTION public.commerce_seal_rules();
DROP TRIGGER commerce_rules_immutable ON public.commerce_destinationrule;
DROP TRIGGER commerce_approval_immutable ON public.commerce_listingapproval;
DROP TRIGGER commerce_policy_immutable ON public.commerce_marketpolicy;
DROP FUNCTION public.commerce_reject_history_change();
"""


class Migration(migrations.Migration):
    dependencies = [("commerce", "0001_initial")]

    operations = [migrations.RunSQL(SQL, REVERSE)]
