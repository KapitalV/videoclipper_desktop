"""Cloud SEO Gallery & Social Publisher (Module 7).

* Uploads rendered 9:16 MP4s and WebP thumbnails directly to Cloudflare R2
  (or any S3-compatible endpoint) via boto3 — zero egress fees on R2.
* Generates the public landing-page HTML with the full OpenGraph video bundle
  and a Google-search JSON-LD VideoObject schema:
      https://watch.electroshorts.com/v/{clip_id}.mp4
  published alongside the media as v/{clip_id}.html.
* Exposes `upload_public_bytes` used by the UGC studio to obtain public URLs
  for lip-sync providers.
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Dict, Optional

import config

PUBLIC_BASE_DEFAULT = "https://watch.electroshorts.com"


class PublishError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Client construction
# ---------------------------------------------------------------------------


def _client_config(provider: Optional[str] = None) -> Dict[str, str]:
    endpoint = config.get_setting("r2_endpoint")
    bucket = config.get_setting("r2_bucket")
    access_key = config.get_setting("r2_access_key")
    secret_key = config.get_setting("r2_secret_key")
    missing = [name for name, value in (
        ("endpoint", endpoint), ("bucket", bucket),
        ("access key", access_key), ("secret key", secret_key),
    ) if not value]
    if missing:
        raise PublishError("Cloud storage is not configured. Missing: " + ", ".join(missing))
    return {
        "endpoint_url": endpoint,
        "bucket": bucket,
        "access_key": access_key,
        "secret_key": secret_key,
        "region": config.get_setting("r2_region", "auto"),
    }


def _boto_client():
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise PublishError("boto3 is not available in this build.") from exc
    cfg = _client_config()
    return boto3.client(
        "s3",
        endpoint_url=cfg["endpoint_url"],
        aws_access_key_id=cfg["access_key"],
        aws_secret_access_key=cfg["secret_key"],
        region_name=cfg["region"],
        config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
    ), cfg


def public_base_url() -> str:
    return (config.get_setting("public_base_url") or PUBLIC_BASE_DEFAULT).rstrip("/")


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------


def upload_file(local_path: Path, key: str, content_type: str) -> str:
    """Upload a local file; returns its public CDN/base URL."""
    client, cfg = _boto_client()
    try:
        client.upload_file(
            str(local_path),
            cfg["bucket"],
            key,
            ExtraArgs={
                "ContentType": content_type,
                "CacheControl": "public, max-age=31536000, immutable",
            },
        )
    except Exception as exc:
        raise PublishError(f"Upload failed for {key}: {exc}") from exc
    return f"{public_base_url()}/{key}"


def upload_public_bytes(data: bytes, filename: str, content_type: str) -> Optional[str]:
    """Best-effort public upload used for lip-sync asset hosting.

    Returns the public URL, or None when storage is not configured (callers
    fall back to Fal storage).
    """
    if not (config.get_setting("r2_endpoint") and config.get_setting("r2_bucket")):
        return None
    try:
        client, cfg = _boto_client()
    except PublishError:
        return None
    key = f"assets/{filename}"
    try:
        client.put_object(
            Bucket=cfg["bucket"], Key=key, Body=data,
            ContentType=content_type, CacheControl="public, max-age=86400",
        )
    except Exception:
        return None
    return f"{public_base_url()}/{key}"


# ---------------------------------------------------------------------------
# SEO landing page (OpenGraph bundle + JSON-LD VideoObject)
# ---------------------------------------------------------------------------


def build_seo_html(
    title: str,
    description: str,
    clip_id: str,
    video_url: str,
    thumb_url: str,
    duration_seconds: float = 30.0,
) -> str:
    """Standalone HTML page with OG video tags and JSON-LD VideoObject schema."""
    safe_title = html.escape(title)
    safe_description = html.escape(description)
    page_url = f"{public_base_url()}/v/{clip_id}.html"
    upload_date = config.STARTUP_ISO  # set once at engine boot

    og_block = "\n".join(
        [
            f'<meta property="og:title" content="{safe_title}">',
            f'<meta property="og:description" content="{safe_description}">',
            f'<meta property="og:type" content="video.other">',
            f'<meta property="og:url" content="{page_url}">',
            f'<meta property="og:image" content="{thumb_url}">',
            f'<meta property="og:video" content="{video_url}">',
            f'<meta property="og:video:url" content="{video_url}">',
            f'<meta property="og:video:secure_url" content="{video_url}">',
            '<meta property="og:video:type" content="video/mp4">',
            '<meta property="og:video:width" content="1080">',
            '<meta property="og:video:height" content="1920">',
            '<meta name="twitter:card" content="player">',
            f'<meta name="twitter:title" content="{safe_title}">',
            f'<meta name="twitter:image" content="{thumb_url}">',
            f'<meta name="twitter:player:stream" content="{video_url}">',
        ]
    )
    json_ld = json_dumps(
        {
            "@context": "https://schema.org",
            "@type": "VideoObject",
            "name": title,
            "description": description,
            "thumbnailUrl": [thumb_url],
            "uploadDate": upload_date,
            "duration": iso8601_duration(duration_seconds),
            "contentUrl": video_url,
            "embedUrl": page_url,
            "publisher": {
                "@type": "Organization",
                "name": "ElectroShorts",
                "url": public_base_url(),
            },
        }
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title} — ElectroShorts</title>
<meta name="description" content="{safe_description}">
{og_block}
<script type="application/ld+json">
{json_ld}
</script>
<style>
  body {{ margin: 0; background: #0b0f1a; color: #f4f4f5; font-family: system-ui, sans-serif;
         display: flex; flex-direction: column; align-items: center; min-height: 100vh; }}
  video {{ width: min(100vw, 405px); height: min(100vh, 720px); background: #000; margin-top: 24px; }}
  h1 {{ font-size: 1.1rem; margin: 16px 12px 4px; text-align: center; }}
  p {{ color: #a1a1aa; font-size: 0.9rem; margin: 0 16px 16px; text-align: center; }}
</style>
</head>
<body>
<video controls playsinline preload="metadata" poster="{thumb_url}" width="1080" height="1920">
  <source src="{video_url}" type="video/mp4">
  Your browser does not support HTML video.
</video>
<h1>{safe_title}</h1>
<p>{safe_description}</p>
</body>
</html>"""


def json_dumps(data: Dict[str, Any]) -> str:
    import json

    return json.dumps(data, ensure_ascii=False, indent=2)


def iso8601_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"PT{hours}H{minutes}M{secs}S" if hours else f"PT{minutes}M{secs}S"


def publish_clip(
    clip_id: str,
    video_path: Path,
    thumb_path: Path,
    title: str,
    description: str,
    duration_seconds: float,
) -> Dict[str, str]:
    """Upload media + landing page; returns all public URLs."""
    video_url = upload_file(video_path, f"v/{clip_id}.mp4", "video/mp4")
    thumb_url = upload_file(thumb_path, f"v/{clip_id}.webp", "image/webp")
    page_html = build_seo_html(title, description, clip_id, video_url, thumb_url, duration_seconds)

    client, cfg = _boto_client()
    page_key = f"v/{clip_id}.html"
    try:
        client.put_object(
            Bucket=cfg["bucket"], Key=page_key, Body=page_html.encode("utf-8"),
            ContentType="text/html; charset=utf-8",
            CacheControl="public, max-age=300",
        )
    except Exception as exc:
        raise PublishError(f"Landing page upload failed: {exc}") from exc
    page_url = f"{public_base_url()}/{page_key}"
    return {"video_url": video_url, "thumb_url": thumb_url, "page_url": page_url, "html": page_html}
