from dataclasses import dataclass
from datetime import timedelta
from io import BytesIO
from logging import getLogger
from pathlib import PurePosixPath
from re import fullmatch
from uuid import UUID, uuid4
from warnings import catch_warnings, simplefilter

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import UploadedFile
from django.core.files.uploadhandler import FileUploadHandler
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from PIL import Image
from rest_framework.exceptions import APIException, ValidationError

from apps.staff.models import StaffSession

from ..models import Product, ProductMedia
from ..permissions import EDIT, OWNER
from .catalog import (
    CatalogConflict,
    audit,
    lock_catalog_writes,
    lock_draft,
    locked_actor,
    update_revision,
)

MAX_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 12
MAX_PIXELS = 16_000_000
FORMAT_DATA = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}
KEY_PATTERN = r"[a-f0-9]{32}\.(jpg|png|webp)"
logger = getLogger(__name__)


class PayloadTooLarge(APIException):
    status_code = 413


class CatalogUploadLimit(FileUploadHandler):
    def __init__(self, request) -> None:
        super().__init__(request)
        self.total = 0

    def receive_data_chunk(self, raw_data: bytes, start: int) -> bytes:
        self.total += len(raw_data)
        if self.total > MAX_BYTES:
            raise PayloadTooLarge
        return raw_data

    def file_complete(self, file_size: int) -> None:
        return None


@dataclass(frozen=True)
class ValidatedImage:
    data: bytes
    content_type: str
    extension: str
    width: int
    height: int


def storage() -> FileSystemStorage:
    return FileSystemStorage(
        location=settings.CATALOG_MEDIA_ROOT,
        file_permissions_mode=0o600,
        directory_permissions_mode=0o700,
    )


def decode_image(file: UploadedFile) -> ValidatedImage:
    if file.size > MAX_BYTES:
        raise PayloadTooLarge
    try:
        with catch_warnings():
            simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(file, formats=list(FORMAT_DATA)) as image:
                width, height = image.size
                if (
                    width < 1
                    or height < 1
                    or width * height > MAX_PIXELS
                    or getattr(image, "n_frames", 1) != 1
                ):
                    raise ValidationError(
                        {"file": ["Use a single-frame image of at most 16 megapixels."]}
                    )
                image_format = image.format
                image.verify()
            file.seek(0)
            with Image.open(file, formats=[image_format]) as image:
                image.load()
                alpha = "A" in image.getbands() or "transparency" in image.info
                mode = "RGBA" if alpha and image_format != "JPEG" else "RGB"
                converted = image.convert(mode)
                with Image.frombytes(
                    mode, converted.size, converted.tobytes()
                ) as cleaned:
                    output = BytesIO()
                    cleaned.save(output, format=image_format)
    except (
        OSError,
        ValueError,
        EOFError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise ValidationError(
            {"file": ["Upload a valid single-frame JPEG, PNG, or WebP image."]}
        ) from None
    data = output.getvalue()
    if len(data) > MAX_BYTES:
        raise PayloadTooLarge
    extension, content_type = FORMAT_DATA[image_format]
    return ValidatedImage(data, content_type, extension, width, height)


def validate_variant(product: Product, variant_id: UUID | None) -> None:
    if (
        variant_id is not None
        and not product.variants.filter(
            pk=variant_id, archived_at__isnull=True
        ).exists()
    ):
        raise ValidationError(
            {"variant_id": ["Select an active variant of this product."]}
        )


def upload(
    session: StaffSession,
    product_id: UUID,
    expected_revision: int,
    image: ValidatedImage,
    *,
    alt_text: str,
    display_order: int = 0,
    variant_id: UUID | None = None,
) -> ProductMedia:
    image_storage = storage()
    saved_key = None
    try:
        with transaction.atomic(durable=True):
            actor = locked_actor(session, EDIT)
            product = lock_draft(product_id, expected_revision)
            validate_variant(product, variant_id)
            if product.media.filter(archived_at__isnull=True).count() >= MAX_IMAGES:
                raise CatalogConflict
            key = f"images/{uuid4().hex}.{image.extension}"
            if image_storage.exists(key):
                raise CatalogConflict
            # Record the candidate before writing so partial writes can be removed.
            saved_key = key
            saved_key = image_storage.save(key, ContentFile(image.data))
            media = product.media.create(
                storage_key=saved_key,
                content_type=image.content_type,
                byte_size=len(image.data),
                width=image.width,
                height=image.height,
                alt_text=alt_text,
                display_order=display_order,
                variant_id=variant_id,
            )
            update_revision(product)
            audit(actor, "media_uploaded", media, product_id=str(product.pk))
            return media
    except Exception:
        if saved_key:
            try:
                image_storage.delete(saved_key)
            except OSError:
                logger.error("Catalog upload cleanup failed; run the orphan audit")
        raise


def lock_active_media(product: Product, media_id: UUID) -> ProductMedia:
    media = get_object_or_404(product.media.select_for_update(), pk=media_id)
    if media.archived_at is not None:
        raise CatalogConflict
    return media


@transaction.atomic
def change_media(
    session: StaffSession,
    product_id: UUID,
    media_id: UUID,
    expected_revision: int,
    values: dict,
) -> ProductMedia:
    actor = locked_actor(session, EDIT)
    product = lock_draft(product_id, expected_revision)
    media = lock_active_media(product, media_id)
    if "variant_id" in values:
        validate_variant(product, values["variant_id"])
        if media.variant_id != values["variant_id"]:
            media.is_primary = False
    for field, value in values.items():
        setattr(media, field, value)
    media.save(update_fields=[*values, "is_primary", "updated_at"])
    update_revision(product)
    audit(
        actor, "media_updated", media, product_id=str(product.pk), fields=sorted(values)
    )
    return media


@transaction.atomic
def make_primary(
    session: StaffSession,
    product_id: UUID,
    media_id: UUID,
    expected_revision: int,
) -> ProductMedia:
    actor = locked_actor(session, EDIT)
    product = lock_draft(product_id, expected_revision)
    media = lock_active_media(product, media_id)
    product.media.filter(
        variant_id=media.variant_id,
        archived_at__isnull=True,
        is_primary=True,
    ).exclude(pk=media.pk).update(is_primary=False, updated_at=timezone.now())
    media.is_primary = True
    media.save(update_fields=["is_primary", "updated_at"])
    update_revision(product)
    audit(actor, "media_primary_selected", media, product_id=str(product.pk))
    return media


@transaction.atomic
def archive_media(
    session: StaffSession,
    product_id: UUID,
    media_id: UUID,
    expected_revision: int,
    reason: str,
) -> ProductMedia:
    actor = locked_actor(session, OWNER)
    product = lock_draft(product_id, expected_revision)
    media = lock_active_media(product, media_id)
    media.archived_at = timezone.now()
    media.save(update_fields=["archived_at", "updated_at"])
    update_revision(product)
    audit(actor, "media_archived", media, product_id=str(product.pk), reason=reason)
    return media


@transaction.atomic
def inspect_orphans(*, apply: bool = False) -> int:
    lock_catalog_writes()
    image_storage = storage()
    if not image_storage.exists("images"):
        return 0
    _, files = image_storage.listdir("images")
    cutoff = timezone.now() - timedelta(days=1)
    count = 0
    for name in files:
        if not fullmatch(KEY_PATTERN, name):
            continue
        key = str(PurePosixPath("images") / name)
        if (
            image_storage.get_modified_time(key) >= cutoff
            or ProductMedia.objects.filter(storage_key=key).exists()
        ):
            continue
        if apply:
            image_storage.delete(key)
        count += 1
    return count
