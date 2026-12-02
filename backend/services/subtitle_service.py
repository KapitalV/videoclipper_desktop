"""Animated karaoke subtitle engine (Module 4).

Converts word-level Whisper timestamps into an Advanced SubStation Alpha
(.ass) file with karaoke-style highlighting:

* Lines are chunked to at most 3-4 words.
* Typography: Impact / Montserrat Black, spec size 28 referenced on a 720x1280
  canvas, scaled proportionally to the 1080x1920 PlayRes (~75 px).
* Unsung words: solid white (&H00FFFFFF) with a 3 px black border.
* Active word: pops to electric yellow (&H0000D7FF) with a 112% scale bump
  that settles back to 100% when the word ends (sung words stay yellow).

The generated file is burned in by video_renderer through ffmpeg's
`-vf ass=<file>` filter (libass).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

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


def _esc_text(value: str) -> str:
    return value.replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def chunk_lines(words: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group words into karaoke lines of <= MAX_WORDS_PER_LINE with natural breaks."""
    lines: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    for position, word in enumerate(words):
        token = str(word.get("word", "")).strip()
        if not token:
            continue
        current.append(word)
        count = len(current)
        ends_sentence = token.rstrip().endswith((".", "!", "?", ";", ":", ","))
        if count >= MAX_WORDS_PER_LINE or (ends_sentence and count >= MIN_WORDS_BEFORE_PUNCT_BREAK):
            lines.append(current)
            current = []
            continue
        # A long pause to the next word also closes the line (needs >= 2 words).
        if position + 1 < len(words):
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


def _word_block(word: Dict[str, Any], line_start: float) -> str:
    """Per-word override block with the karaoke pop animation."""
    rel_start_ms = int(round(max(0.0, float(word["start"]) - line_start) * 1000))
    rel_end_ms = int(round(max(0.0, float(word["end"]) - line_start) * 1000))
    settle_ms = rel_end_ms + POP_SETTLE_MS
    return (
        "{\\r"
        f"\\c{COLOR_WHITE}\\fscx100\\fscy100"
        f"\\t({rel_start_ms},{rel_start_ms},\\c{COLOR_YELLOW}\\fscx{ACTIVE_SCALE}\\fscy{ACTIVE_SCALE})"
        f"\\t({rel_end_ms},{settle_ms},\\fscx100\\fscy100)"
        f"}}{_esc_text(str(word['word']))}"
    )


def format_dialogue(line: List[Dict[str, Any]], style: str) -> str:
    line_start = float(line[0]["start"])
    line_end = float(line[-1]["end"]) + 0.15
    text = " ".join(_word_block(word, line_start) for word in line)
    return (
        f"Dialogue: 0,{_ass_time(line_start)},{_ass_time(line_end)},{style},,0,0,0,,{text}"
    )


def build_style_block(
    style: str,
    play_res_y: int = PLAY_RES_Y,
    font: str = "Impact",
) -> str:
    """Style variant: lower_third (default), center, seam (split layout)."""
    scale = max(0.4, play_res_y / PLAY_RES_Y)
    font_size = max(24, int(round(FONT_SIZE * scale)))
    if style == "seam":
        alignment, margin_v = 2, int(round(SEAM_MARGIN_V * scale))
    elif style == "center":
        alignment, margin_v = 5, int(round(CENTER_MARGIN_V * scale))
    else:
        alignment, margin_v = 2, int(round(LOWER_THIRD_MARGIN_V * scale))
    return (
        "Style: Karaoke,"
        f"{font or 'Impact'},"
        f"{font_size},"
        f"{COLOR_YELLOW},"  # Primary (unused by per-word overrides, kept sane)
        f"{COLOR_WHITE},"   # Secondary
        f"{COLOR_BORDER},"  # Outline
        "&H00000000,"       # Shadow
        "-1,0,0,0,100,100,0,0,1,3,0,"
        f"{alignment},40,40,{margin_v},1"
    )


def build_ass(
    words: List[Dict[str, Any]],
    out_path: Path,
    style: str = "lower_third",
    font: Optional[str] = None,
    output_size: tuple[int, int] = (PLAY_RES_X, PLAY_RES_Y),
) -> Path:
    """Write the .ass subtitle file for a clip; word times must be clip-relative."""
    if not words:
        raise ValueError("No words supplied for subtitle generation.")

    lines = chunk_lines(words)
    if not lines:
        raise ValueError("Transcript produced no subtitle lines.")

    play_res_x, play_res_y = output_size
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
        f"{build_style_block(style, play_res_y, font or 'Impact')}\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events = [format_dialogue(line, "Karaoke") for line in lines]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_path


def write_empty_ass(
    out_path: Path,
    output_size: tuple[int, int] = (PLAY_RES_X, PLAY_RES_Y),
) -> Path:
    """Minimal valid .ass (no events) so renders without words still succeed."""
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
