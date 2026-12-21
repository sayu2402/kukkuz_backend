from django.db import migrations

FORWARD = """
ALTER TABLE catalog_product ADD CONSTRAINT catalog_same_product_food_binding
    FOREIGN KEY (food_profile_version_id, id)
    REFERENCES food_profiles_foodprofileversion (id, profile_id);

CREATE FUNCTION catalog_bump_food_scope() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() = 1 AND OLD.food_scope_revision IS DISTINCT FROM NEW.food_scope_revision THEN
        RAISE EXCEPTION 'Reviewed catalog scope is managed by catalog content changes' USING ERRCODE = '23514';
    END IF;
    IF (OLD.name, OLD.description, OLD.source_reference) IS DISTINCT FROM
       (NEW.name, NEW.description, NEW.source_reference) THEN
        NEW.food_scope_revision := OLD.food_scope_revision + 1;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER catalog_product_food_scope BEFORE UPDATE ON catalog_product FOR EACH ROW
WHEN (OLD.food_scope_revision IS DISTINCT FROM NEW.food_scope_revision OR
      (OLD.name, OLD.description, OLD.source_reference) IS DISTINCT FROM
      (NEW.name, NEW.description, NEW.source_reference))
EXECUTE FUNCTION catalog_bump_food_scope();

CREATE FUNCTION catalog_bump_child_food_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    before_product uuid;
    after_product uuid;
BEGIN
    IF TG_OP <> 'INSERT' THEN before_product := OLD.product_id; END IF;
    IF TG_OP <> 'DELETE' THEN after_product := NEW.product_id; END IF;
    IF TG_OP = 'UPDATE' AND (to_jsonb(OLD) - ARRAY['updated_at', 'first_published_at']) =
       (to_jsonb(NEW) - ARRAY['updated_at', 'first_published_at']) THEN RETURN NULL; END IF;
    UPDATE catalog_product SET food_scope_revision = food_scope_revision + 1
        WHERE id IN (before_product, after_product);
    RETURN NULL;
END $$;

CREATE TRIGGER catalog_variant_food_scope AFTER INSERT OR UPDATE OR DELETE
ON catalog_productvariant FOR EACH ROW EXECUTE FUNCTION catalog_bump_child_food_scope();
CREATE TRIGGER catalog_media_food_scope AFTER INSERT OR UPDATE OR DELETE
ON catalog_productmedia FOR EACH ROW EXECUTE FUNCTION catalog_bump_child_food_scope();
CREATE TRIGGER catalog_membership_food_scope AFTER INSERT OR UPDATE OR DELETE
ON catalog_productcategory FOR EACH ROW EXECUTE FUNCTION catalog_bump_child_food_scope();
"""

REVERSE = """
DROP TRIGGER catalog_membership_food_scope ON catalog_productcategory;
DROP TRIGGER catalog_media_food_scope ON catalog_productmedia;
DROP TRIGGER catalog_variant_food_scope ON catalog_productvariant;
DROP FUNCTION catalog_bump_child_food_scope();
DROP TRIGGER catalog_product_food_scope ON catalog_product;
DROP FUNCTION catalog_bump_food_scope();
ALTER TABLE catalog_product DROP CONSTRAINT catalog_same_product_food_binding;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0003_product_food_profile_version_and_more"),
        ("food_profiles", "0002_food_guards_and_references"),
    ]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
