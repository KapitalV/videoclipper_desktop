"""Animated karaoke subtitle engine (Module 4).

Converts word-level Whisper timestamps into an Advanced SubStation Alpha
(.ass) file with karaoke-style highlighting and customizable YouTube
trending styles:

* Lines are chunked to at most 1-6 words (default 4).
* Supports custom fonts (bundled open-licensed TTFs + Impact), colors
  (base, active pop highlight, outline, opaque pill background), sizes,
  outline thickness, uppercase toggle, and draggable vertical position.
* Backwards-compatible defaults retain white/yellow Impact karaoke styling
  when no overrides are passed.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

PLAY_RES_X = 1080
PLAY_RES_Y = 1920

# Spec typography normalized from a 720x1280 reference canvas.
SPEC_FONT_SIZE = 28
SPEC_REF_HEIGHT = 1280.0
FONT_SIZE = int(round(SPEC_FONT_SIZE * (PLAY_RES_Y / SPEC_REF_HEIGHT)))  # ~75

COLOR_WHITE = "&H00FFFFFF"
COLOR_YELLOW = "&H0000D7FF"   # ASS is BGR: RGB(255, 215, 0) electric yellow
COLOR_BORDER = "&H00000000"

ACTIVE_SCALE = 112
POP_SETTLE_MS = 90

MAX_WORDS_PER_LINE = 4
MAX_LINE_GAP_SECONDS = 0.6
MIN_WORDS_BEFORE_PUNCT_BREAK = 3

SEAM_MARGIN_V = 840           # split layout: bottom margin so text sits at the 120 px seam
LOWER_THIRD_MARGIN_V = 300
CENTER_MARGIN_V = 120
TOP_MARGIN_V = 180


# Map UI / style font names to bundled TTF filename and ASS Fontname
FONT_SPECS: Dict[str, Dict[str, Optional[str]]] = {
    "Impact": {"ass_name": "Impact", "file": None},
    "Montserrat Black": {"ass_name": "Montserrat Black", "file": "Montserrat-Black.ttf"},
    "Anton": {"ass_name": "Anton", "file": "Anton-Regular.ttf"},
    "Poppins ExtraBold": {"ass_name": "Poppins ExtraBold", "file": "Poppins-ExtraBold.ttf"},
    "Bangers": {"ass_name": "Bangers", "file": "Bangers-Regular.ttf"},
    "Inter Bold": {"ass_name": "Inter", "file": "Inter-Bold.ttf"},
}

CAPTION_PRESETS: Dict[str, Dict[str, Any]] = {
    "mrbeast": {
        "preset": "mrbeast",
        "font": "Montserrat Black",
        "font_size": 78,
        "base_color": "#FFFFFF",
        "highlight_color": "#FFD700",
        "outline_color": "#000000",
        "outline_width": 3.5,
        "box_enabled": False,
        "box_color": "#000000",
        "box_opacity": 0.65,
        "uppercase": True,
        "words_per_line": 3,
        "active_scale": 114,
    },
    "hormozi": {
        "preset": "hormozi",
        "font": "Montserrat Black",
        "font_size": 82,
        "base_color": "#FFFFFF",
        "highlight_color": "#39FF14",
        "outline_color": "#000000",
        "outline_width": 4.0,
        "box_enabled": False,
        "box_color": "#000000",
        "box_opacity": 0.65,
        "uppercase": True,
        "words_per_line": 2,
        "active_scale": 116,
    },
    "cyan_pop": {
        "preset": "cyan_pop",
        "font": "Poppins ExtraBold",
        "font_size": 74,
        "base_color": "#FFFFFF",
        "highlight_color": "#00E5FF",
        "outline_color": "#0A0A0C",
        "outline_width": 3.5,
        "box_enabled": False,
        "box_color": "#000000",
        "box_opacity": 0.60,
        "uppercase": False,
        "words_per_line": 3,
        "active_scale": 112,
    },
    "gaming_neon": {
        "preset": "gaming_neon",
        "font": "Bangers",
        "font_size": 86,
        "base_color": "#FFFFFF",
        "highlight_color": "#FF2E54",
        "outline_color": "#000000",
        "outline_width": 4.5,
        "box_enabled": False,
        "box_color": "#000000",
        "box_opacity": 0.65,
        "uppercase": True,
        "words_per_line": 3,
        "active_scale": 115,
    },
    "minimal_pill": {
        "preset": "minimal_pill",
        "font": "Inter Bold",
        "font_size": 62,
        "base_color": "#FFFFFF",
        "highlight_color": "#FFD700",
        "outline_color": "#111114",
        "outline_width": 2.0,
        "box_enabled": True,
        "box_color": "#000000",
        "box_opacity": 0.72,
        "uppercase": False,
        "words_per_line": 4,
        "active_scale": 108,
    },
}


def css_hex_to_ass(color_hex: str, opacity: float = 1.0) -> str:
    """Convert CSS #RRGGBB (+ opacity 0..1) into ASS &HAABBGGRR."""
    raw = str(color_hex or "#FFFFFF").strip().lstrip("#")
    if len(raw) != 6 or any(c not in "0123456789abcdefABCDEF" for c in raw):
        raw = "FFFFFF"
    rr = int(raw[0:2], 16)
    gg = int(raw[2:4], 16)
    bb = int(raw[4:6], 16)
    clamped = max(0.0, min(1.0, float(opacity)))
    alpha = int(round((1.0 - clamped) * 255))
    return f"&H{alpha:02X}{bb:02X}{gg:02X}{rr:02X}"


def resolve_font_spec(font_name: Optional[str]) -> Dict[str, Optional[str]]:
    name = (font_name or "Impact").strip()
    if name in FONT_SPECS:
        return FONT_SPECS[name]
    lowered = name.lower()
    for key, spec in FONT_SPECS.items():
        if key.lower() == lowered or (spec["ass_name"] or "").lower() == lowered:
            return spec
    return {"ass_name": name or "Impact", "file": None}


def prepare_font_for_dir(font_name: Optional[str], target_dir: Path) -> bool:
    """Ensure target_dir/fonts exists and stage the selected bundled TTF inside it."""
    fonts_sub = target_dir / "fonts"
    fonts_sub.mkdir(parents=True, exist_ok=True)
    spec = resolve_font_spec(font_name)
    font_file = spec.get("file")
    if not font_file:
        return False
    src = config.fonts_dir() / font_file
    if not src.is_file():
        return False
    dest = fonts_sub / font_file
    if not dest.is_file() or dest.stat().st_size != src.stat().st_size:
        shutil.copy2(src, dest)
    return True


def normalize_caption_config(
    raw: Optional[Dict[str, Any]],
    style: str = "lower_third",
    font: Optional[str] = None,
) -> Dict[str, Any]:
    """Merge user/preset overrides into complete normalized caption settings."""
    cfg: Dict[str, Any] = {
        "enabled": True,
        "preset": "mrbeast",
        "font": font or "Impact",
        "font_size": FONT_SIZE,
        "base_color": "#FFFFFF",
        "highlight_color": "#FFD700",
        "outline_color": "#000000",
        "outline_width": 3.0,
        "box_enabled": False,
        "box_color": "#000000",
        "box_opacity": 0.65,
        "uppercase": False,
        "words_per_line": MAX_WORDS_PER_LINE,
        "active_scale": ACTIVE_SCALE,
        "position_preset": style or "lower_third",
        "y_pct": None,
    }
    if not raw or not isinstance(raw, dict):
        return cfg

    preset_name = str(raw.get("preset") or "").strip().lower()
    if preset_name in CAPTION_PRESETS:
        cfg.update(CAPTION_PRESETS[preset_name])

    for key in (
        "enabled", "preset", "font", "font_size", "base_color",
        "highlight_color", "outline_color", "outline_width", "box_enabled",
        "box_color", "box_opacity", "uppercase", "words_per_line",
        "active_scale", "position_preset", "y_pct",
    ):
        if key in raw and raw[key] is not None and raw[key] != "":
            cfg[key] = raw[key]
    if not cfg.get("position_preset"):
        cfg["position_preset"] = style or "lower_third"
    return cfg


def _esc_text(value: str) -> str:
    return value.replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def chunk_lines(
    words: List[Dict[str, Any]],
    max_words_per_line: int = MAX_WORDS_PER_LINE,
) -> List[List[Dict[str, Any]]]:
    """Group words into karaoke lines of <= max_words_per_line with natural breaks."""
    limit = max(1, min(6, int(max_words_per_line or MAX_WORDS_PER_LINE)))
    min_punct_break = 1 if limit <= 2 else min(MIN_WORDS_BEFORE_PUNCT_BREAK, limit)
    lines: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    for position, word in enumerate(words):
        token = str(word.get("word", "")).strip()
        if not token:
            continue
        current.append(word)
        count = len(current)
        ends_sentence = token.rstrip().endswith((".", "!", "?", ";", ":", ","))
        if count >= limit or (ends_sentence and count >= min_punct_break):
            lines.append(current)
            current = []
            continue
        # A long pause to the next word also closes the line (needs >= 2 words when limit > 1).
        if position + 1 < len(words) and limit > 1:
            gap = float(words[position + 1]["start"]) - float(word["end"])
            if gap > MAX_LINE_GAP_SECONDS and count >= 2:
                lines.append(current)
                current = []
    if current:
        lines.append(current)
    return [line for line in lines if line]


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours:d}:{minutes:02d}:{secs:05.2f}"


def _word_block(
    word: Dict[str, Any],
    line_start: float,
    *,
    base_ass: str = COLOR_WHITE,
    highlight_ass: str = COLOR_YELLOW,
    active_scale: int = ACTIVE_SCALE,
    uppercase: bool = False,
) -> str:
    """Per-word override block with the karaoke pop animation."""
    rel_start_ms = int(round(max(0.0, float(word["start"]) - line_start) * 1000))
    rel_end_ms = int(round(max(0.0, float(word["end"]) - line_start) * 1000))
    settle_ms = rel_end_ms + POP_SETTLE_MS
    token = _esc_text(str(word["word"]))
    if uppercase:
        token = token.upper()
    return (
        "{\\r"
        f"\\c{base_ass}\\fscx100\\fscy100"
        f"\\t({rel_start_ms},{rel_start_ms},\\c{highlight_ass}\\fscx{active_scale}\\fscy{active_scale})"
        f"\\t({rel_end_ms},{settle_ms},\\fscx100\\fscy100)"
        f"}}{token}"
    )


def format_dialogue(
    line: List[Dict[str, Any]],
    style: str,
    *,
    base_ass: str = COLOR_WHITE,
    highlight_ass: str = COLOR_YELLOW,
    active_scale: int = ACTIVE_SCALE,
    uppercase: bool = False,
    pos_override: Optional[tuple[int, int]] = None,
) -> str:
    line_start = float(line[0]["start"])
    line_end = float(line[-1]["end"]) + 0.15
    pos_prefix = ""
    if pos_override is not None:
        pos_prefix = f"{{\\an5\\pos({int(pos_override[0])},{int(pos_override[1])})}}"
    text = pos_prefix + " ".join(
        _word_block(
            word,
            line_start,
            base_ass=base_ass,
            highlight_ass=highlight_ass,
            active_scale=active_scale,
            uppercase=uppercase,
        )
        for word in line
    )
    return (
        f"Dialogue: 0,{_ass_time(line_start)},{_ass_time(line_end)},{style},,0,0,0,,{text}"
    )


def build_style_block(
    style: str,
    play_res_y: int = PLAY_RES_Y,
    font: str = "Impact",
    *,
    caption_config: Optional[Dict[str, Any]] = None,
) -> str:
    """Style variant: lower_third (default), center, seam (split layout), top, or custom y_pct."""
    cfg = normalize_caption_config(caption_config, style=style, font=font)
    scale = max(0.4, play_res_y / PLAY_RES_Y)
    requested_font_size = int(cfg.get("font_size") or FONT_SIZE)
    font_size = max(24, int(round(requested_font_size * scale)))

    font_spec = resolve_font_spec(str(cfg.get("font") or font or "Impact"))
    ass_font_name = font_spec["ass_name"] or "Impact"

    pos_preset = str(cfg.get("position_preset") or style or "lower_third")
    if pos_preset == "seam":
        alignment, margin_v = 2, int(round(SEAM_MARGIN_V * scale))
    elif pos_preset == "center":
        alignment, margin_v = 5, int(round(CENTER_MARGIN_V * scale))
    elif pos_preset == "top":
        alignment, margin_v = 8, int(round(TOP_MARGIN_V * scale))
    else:
        alignment, margin_v = 2, int(round(LOWER_THIRD_MARGIN_V * scale))

    if cfg.get("y_pct") is not None:
        alignment, margin_v = 5, 0

    primary_ass = css_hex_to_ass(str(cfg["highlight_color"]))
    secondary_ass = css_hex_to_ass(str(cfg["base_color"]))
    if bool(cfg.get("box_enabled")):
        border_style = 3
        outline_px = max(6.0, float(cfg.get("outline_width", 3.0)) + 5.0)
        outline_ass = css_hex_to_ass(str(cfg["box_color"]), float(cfg.get("box_opacity", 0.65)))
        back_ass = "&H80000000"
        shadow_px = 1
    else:
        border_style = 1
        outline_px = max(0.0, float(cfg.get("outline_width", 3.0)))
        outline_ass = css_hex_to_ass(str(cfg["outline_color"]))
        back_ass = "&H00000000"
        shadow_px = 0

    outline_str = f"{outline_px:g}"
    return (
        "Style: Karaoke,"
        f"{ass_font_name},"
        f"{font_size},"
        f"{primary_ass},"
        f"{secondary_ass},"
        f"{outline_ass},"
        f"{back_ass},"
        f"-1,0,0,0,100,100,0,0,{border_style},{outline_str},{shadow_px},"
        f"{alignment},40,40,{margin_v},1"
    )


def build_ass(
    words: List[Dict[str, Any]],
    out_path: Path,
    style: str = "lower_third",
    font: Optional[str] = None,
    output_size: tuple[int, int] = (PLAY_RES_X, PLAY_RES_Y),
    caption_config: Optional[Dict[str, Any]] = None,
) -> Path:
    """Write the .ass subtitle file for a clip; word times must be clip-relative."""
    cfg = normalize_caption_config(caption_config, style=style, font=font)
    if not bool(cfg.get("enabled", True)):
        return write_empty_ass(out_path, output_size=output_size)

    if not words:
        raise ValueError("No words supplied for subtitle generation.")

    lines = chunk_lines(words, max_words_per_line=int(cfg.get("words_per_line") or MAX_WORDS_PER_LINE))
    if not lines:
        raise ValueError("Transcript produced no subtitle lines.")

    play_res_x, play_res_y = output_size
    prepare_font_for_dir(str(cfg.get("font") or font or "Impact"), out_path.parent)

    header = (
        "[Script Info]\n"
        "; Generated by ElectroShorts karaoke engine\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{build_style_block(style, play_res_y, str(cfg.get('font') or font or 'Impact'), caption_config=cfg)}\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    base_ass = css_hex_to_ass(str(cfg["base_color"]))
    highlight_ass = css_hex_to_ass(str(cfg["highlight_color"]))
    active_scale = int(cfg.get("active_scale") or ACTIVE_SCALE)
    uppercase = bool(cfg.get("uppercase", False))

    pos_override: Optional[tuple[int, int]] = None
    if cfg.get("y_pct") is not None:
        clamped_y = max(0.06, min(0.94, float(cfg["y_pct"])))
        pos_override = (play_res_x // 2, int(round(play_res_y * clamped_y)))

    events = [
        format_dialogue(
            line,
            "Karaoke",
            base_ass=base_ass,
            highlight_ass=highlight_ass,
            active_scale=active_scale,
            uppercase=uppercase,
            pos_override=pos_override,
        )
        for line in lines
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_path


def write_empty_ass(
    out_path: Path,
    output_size: tuple[int, int] = (PLAY_RES_X, PLAY_RES_Y),
) -> Path:
    """Minimal valid .ass (no events) so renders without words still succeed."""
    prepare_font_for_dir("Impact", out_path.parent)
    play_res_x, play_res_y = output_size
    header = (
        "[Script Info]\n"
        "; Generated by ElectroShorts karaoke engine (empty)\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{build_style_block('lower_third', play_res_y)}\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header, encoding="utf-8")
    return out_path


def clip_words(transcript_words: List[Dict[str, Any]], start: float, end: float) -> List[Dict[str, Any]]:
    """Extract words inside [start, end] and rebase their timestamps to 0."""
    selected = [
        word for word in transcript_words
        if float(word["end"]) > start - 0.05 and float(word["start"]) < end + 0.05
    ]
    clip_len = max(0.05, float(end) - float(start))
    rebased = []
    for word in selected:
        rel_start = min(clip_len - 0.05, max(0.0, float(word["start"]) - start))
        rel_end = min(clip_len, max(rel_start + 0.05, float(word["end"]) - start))
        rebased.append(
            {
                "word": word["word"],
                "start": round(rel_start, 3),
                "end": round(rel_end, 3),
                "probability": word.get("probability", 1.0),
            }
        )
    return rebased
