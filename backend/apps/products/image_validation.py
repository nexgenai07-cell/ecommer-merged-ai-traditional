# PATH: apps/products/image_validation.py
#
# NEW (Bug 14): an uploaded product image bigger than the storage limit
# used to reach Cloudinary and come back as a 500 server error. It is now
# checked FIRST and answered with a clear 400 message.

MAX_PRODUCT_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
ALLOWED_PRODUCT_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}

IMAGE_TOO_LARGE_MESSAGE = "Image size is too large, maximum allowed size is 5 MB."
IMAGE_TYPE_MESSAGE = "Only JPG, PNG, WEBP or GIF images are allowed."


def get_product_image_error(file):
    """Error message for an unacceptable image, or None when it is fine
    (or when no file was sent)."""
    if file is None:
        return None
    if file.size > MAX_PRODUCT_IMAGE_BYTES:
        return IMAGE_TOO_LARGE_MESSAGE
    content_type = (getattr(file, "content_type", "") or "").lower()
    if content_type and content_type not in ALLOWED_PRODUCT_IMAGE_TYPES:
        return IMAGE_TYPE_MESSAGE
    return None
