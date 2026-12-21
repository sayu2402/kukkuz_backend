from datetime import timedelta
from io import BytesIO
from os import utime
from pathlib import Path
from time import time
from unittest.mock import patch
from uuid import uuid4

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from PIL import Image, PngImagePlugin
from rest_framework.test import APIClient

from ..models import ProductMedia
from ..services import media
from .helpers import PUBLIC, CatalogTestCase, image_file


class MediaTests(CatalogTestCase):
    def test_variant_association_fallback_ordering_and_primaries(self):
        product, variant, general = self.draft_ready()
        second = self.variant(product, "SYNTHETIC-FALLBACK")
        specific = self.primary(
            product, self.image(product, variant_id=variant["id"], display_order=9)
        )
        another = self.image(product, variant_id=variant["id"], display_order=2)
        self.publish(product)
        path = PUBLIC + f"products/{product['slug']}/variants/"
        actual = self.envelope(APIClient().get(path + variant["id"] + "/"), 200)["data"]
        self.assertEqual(
            [entry["id"] for entry in actual["images"]],
            [another["id"], specific["id"], general["id"]],
        )
        self.assertEqual(actual["primary_image"]["id"], specific["id"])
        actual = self.envelope(APIClient().get(path + second["id"] + "/"), 200)["data"]
        self.assertEqual([entry["id"] for entry in actual["images"]], [general["id"]])
        self.assertEqual(actual["primary_image"]["id"], general["id"])
        image = APIClient().get(actual["primary_image"]["url"], HTTP_ACCEPT="image/png")
        self.assertEqual(image.status_code, 200)
        self.assertTrue(image.streaming)
        self.assertTrue(b"".join(image.streaming_content))

    def test_rejects_foreign_variant_at_api_and_database(self):
        product = self.product()
        other = self.product("second")
        variant = self.variant(other)
        self.image(product, variant_id=variant["id"], status=400)
        image = self.image(product)
        path = f"products/{product['id']}/media/{image['id']}/"
        self.write(
            path,
            {**self.revision(product), "variant_id": variant["id"]},
            400,
            method="patch",
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductMedia.objects.filter(pk=image["id"]).update(variant_id=variant["id"])

    def test_general_preview_is_protected_and_withdrawal_and_archive_block_public_bytes(
        self,
    ):
        product, _, image = self.draft_ready()
        public = PUBLIC + f"products/{product['slug']}/media/{image['id']}/content/"
        self.envelope(APIClient().get(public), 404)
        self.envelope(APIClient().get(image["url"]), 403)
        preview = self.client.get(image["url"], HTTP_ACCEPT="image/png")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["Cache-Control"], "no-store")
        self.assertTrue(b"".join(preview.streaming_content))
        self.publish(product)
        image_response = APIClient().get(public)
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.headers["Cache-Control"], "no-store")
        self.assertTrue(b"".join(image_response.streaming_content))
        self.write(
            f"products/{product['id']}/withdraw/",
            {**self.revision(product), "reason": "Fixture"},
            200,
        )
        self.envelope(APIClient().get(public), 404)
        self.write(
            f"products/{product['id']}/media/{image['id']}/archive/",
            {**self.revision(product), "reason": "Fixture"},
            200,
        )
        replacement = self.primary(product, self.image(product))
        self.publish(product)
        new_public = (
            PUBLIC + f"products/{product['slug']}/media/{replacement['id']}/content/"
        )
        replacement_response = APIClient().get(new_public, HTTP_ACCEPT="image/png")
        self.assertEqual(replacement_response.status_code, 200)
        self.assertTrue(b"".join(replacement_response.streaming_content))
        self.envelope(APIClient().get(public), 404)

    def test_public_image_checks_product_visibility_in_the_image_query(self):
        product, _, image = self.draft_ready()
        self.publish(product)
        public = PUBLIC + f"products/{product['slug']}/media/{image['id']}/content/"
        client = APIClient()
        with self.assertNumQueries(1):
            response = client.get(public)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content))

        self.write(
            f"products/{product['id']}/archive/",
            {**self.revision(product), "reason": "Fixture"},
            200,
        )
        self.envelope(client.get(public), 404)
        self.envelope(client.get(image["url"]), 403)

    def test_upload_detects_format_and_reencodes_without_metadata(self):
        product = self.product()
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("comment", "synthetic metadata to strip")
        entry = self.image(product, file=image_file(pnginfo=metadata))
        record = ProductMedia.objects.get(pk=entry["id"])
        self.assertRegex(record.storage_key, r"^images/[a-f0-9]{32}\.png$")
        self.assertNotIn("storage_key", entry)
        with (
            media.storage().open(record.storage_key, "rb") as saved,
            Image.open(saved) as decoded,
        ):
            self.assertNotIn("comment", decoded.info)
            self.assertEqual(decoded.format, "PNG")
        for image_format, content_type in [
            ("JPEG", "image/jpeg"),
            ("WEBP", "image/webp"),
        ]:
            with self.subTest(image_format=image_format):
                self.assertEqual(
                    self.image(product, file=image_file(image_format))["content_type"],
                    content_type,
                )

    def test_upload_rejects_invalid_animated_large_and_unknown_input(self):
        product = self.product()
        self.image(
            product,
            file=SimpleUploadedFile("fake.png", b"not a png", "image/png"),
            status=400,
        )
        self.image(product, file=image_file("GIF"), status=400)
        animated = BytesIO()
        with (
            Image.new("RGBA", (4, 4), "red") as first,
            Image.new("RGBA", (4, 4), "blue") as second,
        ):
            first.save(animated, format="PNG", save_all=True, append_images=[second])
        self.image(
            product,
            file=SimpleUploadedFile("animated.png", animated.getvalue()),
            status=400,
        )
        self.image(product, file=image_file(size=(4001, 4000)), status=400)
        self.image(
            product,
            file=SimpleUploadedFile("large.png", b"x" * (media.MAX_BYTES + 1)),
            status=413,
        )
        self.image(product, remote_url="https://example.invalid/file.png", status=400)
        self.assertFalse(ProductMedia.objects.exists())

    def test_media_count_is_capped_across_variant_and_general_images(self):
        product = self.product()
        variant = self.variant(product)
        for _ in range(6):
            self.image(product)
            self.image(product, variant_id=variant["id"])
        self.image(product, status=409)
        self.assertEqual(ProductMedia.objects.count(), 12)

    def test_database_failure_cleans_written_file_and_orphan_check_preserves_references(
        self,
    ):
        product = self.product()
        image_storage = media.storage()
        original = self.image(product)
        referenced = ProductMedia.objects.get(pk=original["id"]).storage_key
        orphan = image_storage.save(
            f"images/{uuid4().hex}.png", ContentFile(b"synthetic orphan")
        )
        for key in (orphan, referenced):
            old = time() - timedelta(days=2).total_seconds()
            utime(image_storage.path(key), (old, old))
        with patch.object(media, "audit", side_effect=RuntimeError("fixture rollback")):
            with self.assertRaises(RuntimeError):
                self.image(product)
        self.assertEqual(ProductMedia.objects.count(), 1)
        self.assertEqual(len(list(Path(image_storage.location, "images").iterdir())), 2)
        self.assertEqual(media.inspect_orphans(), 1)
        self.assertTrue(image_storage.exists(orphan))
        self.assertEqual(media.inspect_orphans(apply=True), 1)
        self.assertTrue(image_storage.exists(referenced))
        self.assertFalse(image_storage.exists(orphan))

    def test_storage_failure_cleans_partial_file_without_advancing_revision(self):
        product = self.product()
        image_storage = media.storage()
        revision = self.revision(product)
        save = image_storage.save

        def fail_after_write(key, content):
            save(key, ContentFile(b"partial file"))
            raise OSError("Synthetic storage failure")

        with (
            patch.object(media, "storage", return_value=image_storage),
            patch.object(image_storage, "save", side_effect=fail_after_write),
        ):
            with self.assertRaises(OSError):
                self.image(product)

        self.assertFalse(ProductMedia.objects.exists())
        self.assertEqual(self.revision(product), revision)
        self.assertEqual(image_storage.listdir("images"), ([], []))
