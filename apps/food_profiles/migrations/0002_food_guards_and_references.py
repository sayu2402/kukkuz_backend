from datetime import date

from django.db import migrations

CHILDREN = (
    "ingredientdeclaration",
    "allergendeclaration",
    "nutritionpanel",
    "nutrientvalue",
    "storagerule",
    "variantlabel",
    "labelparty",
    "evidencereference",
)

FORWARD = """
ALTER TABLE food_profiles_foodprofileversion ADD CONSTRAINT food_same_profile_predecessor
    FOREIGN KEY (predecessor_id, profile_id)
    REFERENCES food_profiles_foodprofileversion (id, profile_id);
ALTER TABLE food_profiles_ingredientdeclaration ADD CONSTRAINT food_same_version_ingredient_parent
    FOREIGN KEY (version_id, parent_position)
    REFERENCES food_profiles_ingredientdeclaration (version_id, position)
    DEFERRABLE INITIALLY DEFERRED;

CREATE FUNCTION food_guard_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Food profile versions are retained' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'draft' OR NEW.reviewed_scope_revision IS NOT NULL THEN
            RAISE EXCEPTION 'New food profile versions start as drafts' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF (OLD.id, OLD.profile_id, OLD.number, OLD.predecessor_id, OLD.synthetic, OLD.created_at, OLD.created_by_id)
       IS DISTINCT FROM
       (NEW.id, NEW.profile_id, NEW.number, NEW.predecessor_id, NEW.synthetic, NEW.created_at, NEW.created_by_id)
       OR OLD.discarded_at IS NOT NULL THEN
        RAISE EXCEPTION 'Food profile version identity is immutable' USING ERRCODE = '23514';
    END IF;
    IF OLD.state <> 'draft' AND (
        to_jsonb(OLD) - ARRAY['state', 'revision', 'updated_at', 'valid_until']
        IS DISTINCT FROM
        to_jsonb(NEW) - ARRAY['state', 'revision', 'updated_at', 'valid_until']
    ) THEN
        RAISE EXCEPTION 'Submitted food content is sealed' USING ERRCODE = '23514';
    END IF;
    IF OLD.state <> 'draft' AND OLD.state = NEW.state AND OLD IS DISTINCT FROM NEW THEN
        RAISE EXCEPTION 'Sealed food versions change only through a decision' USING ERRCODE = '23514';
    END IF;
    IF OLD.valid_until IS DISTINCT FROM NEW.valid_until AND
       (OLD.state, NEW.state) <> ('submitted', 'approved') THEN
        RAISE EXCEPTION 'Approval validity is sealed' USING ERRCODE = '23514';
    END IF;
    IF OLD.state IS DISTINCT FROM NEW.state AND NOT (
        (OLD.state, NEW.state) IN (('draft', 'submitted'), ('submitted', 'approved'),
            ('submitted', 'rejected'), ('approved', 'superseded'), ('approved', 'revoked'))
        AND NEW.revision = OLD.revision + 1
        AND NEW.discarded_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Invalid food profile transition' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER food_guard_version_row BEFORE INSERT OR UPDATE OR DELETE
    ON food_profiles_foodprofileversion FOR EACH ROW EXECUTE FUNCTION food_guard_version();

CREATE FUNCTION food_require_decision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state IS DISTINCT FROM NEW.state AND NOT EXISTS (
        SELECT 1 FROM food_profiles_fooddecision
        WHERE version_id = NEW.id AND action = NEW.state
    ) THEN
        RAISE EXCEPTION 'Food version transition requires a decision' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER food_version_has_decision AFTER UPDATE ON food_profiles_foodprofileversion
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION food_require_decision();

CREATE FUNCTION food_guard_decision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Food approval history is append-only' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM food_profiles_foodprofileversion
        WHERE id = NEW.version_id AND state = NEW.action)
        OR (NEW.evidence_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM food_profiles_evidencereference
            WHERE id = NEW.evidence_id AND version_id = NEW.version_id
        )) THEN
        RAISE EXCEPTION 'Food decision must match its version' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM staff_staffidentity WHERE id = NEW.actor_id AND enabled
            AND totp_nonce IS NOT NULL AND (role = 'owner'
                OR (NEW.action = 'submitted' AND role = 'operator'))
    ) THEN
        RAISE EXCEPTION 'Food decision requires authorized staff' USING ERRCODE = '23514';
    END IF;
    IF NEW.action = 'approved' AND EXISTS (
        SELECT 1 FROM food_profiles_foodprofileversion WHERE id = NEW.version_id AND NOT synthetic
    ) AND (length(btrim(NEW.verification_reference)) = 0 OR NOT EXISTS (
        SELECT 1 FROM food_profiles_evidencereference WHERE id = NEW.evidence_id
            AND kind = 'qualified_review' AND variant_id IS NULL
    ) OR EXISTS (
        SELECT 1 FROM food_profiles_fooddecision WHERE version_id = NEW.version_id
            AND action = 'submitted' AND actor_id = NEW.actor_id
    ) OR EXISTS (
        SELECT 1 FROM food_profiles_foodprofileversion WHERE id = NEW.version_id
            AND created_by_id = NEW.actor_id
    ) OR EXISTS (
        SELECT 1 FROM catalog_catalogauditevent WHERE subject_type = 'food_version'
            AND subject_id = NEW.version_id AND actor_id = NEW.actor_id
            AND action IN ('food_draft_updated', 'food_evidence_updated')
    )) THEN
        RAISE EXCEPTION 'Commercial approvals require independent qualified review evidence' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER food_decision_history_guard BEFORE INSERT OR UPDATE OR DELETE
    ON food_profiles_fooddecision FOR EACH ROW EXECUTE FUNCTION food_guard_decision();

CREATE FUNCTION food_guard_child() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    owner_version uuid;
    owner_product uuid;
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.version_id IS DISTINCT FROM NEW.version_id THEN
        RAISE EXCEPTION 'Food child cannot be reparented' USING ERRCODE = '23514';
    END IF;
    owner_version := CASE WHEN TG_OP = 'DELETE' THEN OLD.version_id ELSE NEW.version_id END;
    SELECT profile_id INTO owner_product FROM food_profiles_foodprofileversion
        WHERE id = owner_version AND state = 'draft' AND discarded_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Food content can only change in a working draft' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF TG_TABLE_NAME IN ('food_profiles_variantlabel', 'food_profiles_evidencereference') THEN
        IF NEW.variant_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM catalog_productvariant WHERE id = NEW.variant_id AND product_id = owner_product
        ) THEN
            RAISE EXCEPTION 'Food variant must belong to the product' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME = 'food_profiles_variantlabel' THEN
        IF NEW.panel_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM catalog_productmedia WHERE id = NEW.panel_id
                AND product_id = owner_product AND variant_id = NEW.variant_id
        ) THEN
            RAISE EXCEPTION 'Label media must belong to the variant' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'food_profiles_labelparty' THEN
        IF NOT EXISTS (SELECT 1 FROM food_profiles_variantlabel
            WHERE id = NEW.label_id AND version_id = NEW.version_id) THEN
            RAISE EXCEPTION 'Label party must belong to the version' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
""" + "\n".join(
    f"CREATE TRIGGER food_seal_{table} BEFORE INSERT OR UPDATE OR DELETE"
    f" ON food_profiles_{table} FOR EACH ROW EXECUTE FUNCTION food_guard_child();"
    for table in CHILDREN
)

REVERSE = (
    "\n".join(
        f"DROP TRIGGER food_seal_{table} ON food_profiles_{table};"
        for table in CHILDREN
    )
    + """
DROP FUNCTION food_guard_child();
DROP TRIGGER food_decision_history_guard ON food_profiles_fooddecision;
DROP FUNCTION food_guard_decision();
DROP TRIGGER food_version_has_decision ON food_profiles_foodprofileversion;
DROP FUNCTION food_require_decision();
DROP TRIGGER food_guard_version_row ON food_profiles_foodprofileversion;
DROP FUNCTION food_guard_version();
ALTER TABLE food_profiles_ingredientdeclaration DROP CONSTRAINT food_same_version_ingredient_parent;
ALTER TABLE food_profiles_foodprofileversion DROP CONSTRAINT food_same_profile_predecessor;
"""
)

REFERENCE_CODES = {
    "gluten-cereal": "Cereals containing gluten",
    "crustacean": "Crustacean",
    "milk": "Milk",
    "egg": "Egg",
    "fish": "Fish",
    "peanut": "Peanut",
    "tree-nut": "Tree nut",
    "soy": "Soy",
    "sulphite": "Sulphite",
}


def seed_references(apps, schema_editor):
    reference = apps.get_model("food_profiles", "AllergenReference")
    reference.objects.using(schema_editor.connection.alias).bulk_create(
        [
            reference(
                code=code,
                label=label,
                effective_from=date(2022, 7, 1),
                citation=(
                    "https://www.fssai.gov.in/docs/food-law/regulations/"
                    "Comp_Labelling%20Display_Version%20VIII_09_09_2025.pdf#page=19"
                ),
            )
            for code, label in REFERENCE_CODES.items()
        ]
    )


def remove_references(apps, schema_editor):
    reference = apps.get_model("food_profiles", "AllergenReference")
    reference.objects.using(schema_editor.connection.alias).filter(
        pk__in=REFERENCE_CODES
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("food_profiles", "0001_initial")]
    operations = [
        migrations.RunSQL(FORWARD, REVERSE),
        migrations.RunPython(seed_references, remove_references),
    ]
