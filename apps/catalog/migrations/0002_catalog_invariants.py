from django.db import migrations

FORWARD = """
ALTER TABLE catalog_productmedia
ADD CONSTRAINT catalog_media_variant_same_product
FOREIGN KEY (variant_id, product_id)
REFERENCES catalog_productvariant (id, product_id);

CREATE FUNCTION catalog_guard_identifier() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Catalog identifiers are reserved; archive the record'
            USING ERRCODE = '23514', CONSTRAINT = 'catalog_identifier_retention';
    END IF;
    IF OLD.id IS DISTINCT FROM NEW.id THEN
        RAISE EXCEPTION 'Catalog identities are immutable'
            USING ERRCODE = '23514', CONSTRAINT = 'catalog_identity_immutable';
    END IF;
    IF TG_TABLE_NAME = 'catalog_productvariant' THEN
        IF OLD.sku IS DISTINCT FROM NEW.sku OR OLD.product_id IS DISTINCT FROM NEW.product_id THEN
            RAISE EXCEPTION 'The SKU and product are immutable'
                USING ERRCODE = '23514', CONSTRAINT = 'catalog_sku_immutable';
        END IF;
        IF OLD.first_published_at IS NOT NULL AND
            (OLD.first_published_at, OLD.net_weight_value, OLD.net_weight_unit, OLD.packaging_type)
            IS DISTINCT FROM
            (NEW.first_published_at, NEW.net_weight_value, NEW.net_weight_unit, NEW.packaging_type)
        THEN
            RAISE EXCEPTION 'Published packaging is immutable'
                USING ERRCODE = '23514', CONSTRAINT = 'catalog_published_variant_immutable';
        END IF;
    ELSIF OLD.slug IS DISTINCT FROM NEW.slug THEN
        RAISE EXCEPTION 'The catalog slug is immutable'
            USING ERRCODE = '23514', CONSTRAINT = 'catalog_slug_immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER catalog_category_identifiers
BEFORE UPDATE OR DELETE ON catalog_category
FOR EACH ROW EXECUTE FUNCTION catalog_guard_identifier();
CREATE TRIGGER catalog_product_identifiers
BEFORE UPDATE OR DELETE ON catalog_product
FOR EACH ROW EXECUTE FUNCTION catalog_guard_identifier();
CREATE TRIGGER catalog_variant_identifiers
BEFORE UPDATE OR DELETE ON catalog_productvariant
FOR EACH ROW EXECUTE FUNCTION catalog_guard_identifier();
"""

REVERSE = """
DROP TRIGGER catalog_variant_identifiers ON catalog_productvariant;
DROP TRIGGER catalog_product_identifiers ON catalog_product;
DROP TRIGGER catalog_category_identifiers ON catalog_category;
DROP FUNCTION catalog_guard_identifier();
ALTER TABLE catalog_productmedia DROP CONSTRAINT catalog_media_variant_same_product;
"""


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
