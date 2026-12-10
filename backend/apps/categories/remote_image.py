# PATH: apps/categories/remote_image.py

import io
import ipaddress
import socket
import uuid
from urllib.parse import urljoin, urlparse

import requests
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework import serializers

MAX_SIZE = 5 * 1024 * 1024  # 5MB
MAX_REDIRECTS = 3
ALLOWED_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "image/*,*/*;q=0.8",
}


def _assert_public_host(url):
    """SSRF protection: private / internal IPs par request nahi jaye gi."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise serializers.ValidationError(
            "Sirf http/https image URL allowed hai."
        )
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        raise serializers.ValidationError("Image URL ka host resolve nahi hua.")

    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            raise serializers.ValidationError("Ye URL allowed nahi hai.")


def download_image_from_url(url):
    """
    Kisi bhi website ki image URL se image download karke
    SimpleUploadedFile return karta hai (CloudinaryField isi type ko upload karta hai).
    """
    current = url

    for _ in range(MAX_REDIRECTS + 1):
        _assert_public_host(current)

        try:
            resp = requests.get(
                current,
                headers=HEADERS,
                stream=True,
                timeout=10,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise serializers.ValidationError("Image download nahi ho saki.")

        try:
            # Redirect ko manually follow karte hain taake har hop par IP check ho
            if resp.is_redirect and resp.headers.get("Location"):
                current = urljoin(current, resp.headers["Location"])
                continue

            if resp.status_code != 200:
                raise serializers.ValidationError(
                    "Is website se image download nahi ho saki."
                )

            content_type = (
                resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
            )
            if content_type not in ALLOWED_TYPES:
                raise serializers.ValidationError(
                    "Ye URL image nahi hai (jpg, png, webp, gif allowed)."
                )

            chunks = []
            total = 0
            for chunk in resp.iter_content(8192):
                total += len(chunk)
                if total > MAX_SIZE:
                    raise serializers.ValidationError("Image 5MB se bari hai.")
                chunks.append(chunk)
            data = b"".join(chunks)
        finally:
            resp.close()

        # Asli image hai ya nahi, Pillow se verify
        try:
            Image.open(io.BytesIO(data)).verify()
        except Exception:
            raise serializers.ValidationError("Download ki hui file image nahi hai.")

        filename = f"category_{uuid.uuid4().hex}.{ALLOWED_TYPES[content_type]}"
        return SimpleUploadedFile(filename, data, content_type=content_type)

    raise serializers.ValidationError("Bohat zyada redirects hain.")