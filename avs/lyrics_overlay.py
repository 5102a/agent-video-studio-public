"""Pillow RGBA dynamic bilingual lyrics overlay engine and CJK font resolver (M4).

Default mode is ``overlay_layer`` (pure offline Pillow RGBA compositing, zero
libass dependency). Requests for ``ass_burnin`` probe local FFmpeg for the
``ass`` filter and fail closed with ``libass_unavailable`` when missing.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .contracts import ContractError
from .mv_templates._base import hex_to_rgb, smoothstep

_NO_BREAK_LEADING_PUNCT = set("，。、！？；：）》】」』”’,.!?;:)]}")
_CJK_CHAR_RE = re.compile(r"[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]")


def has_ffmpeg_libass(timeout: float = 10.0) -> bool:
    """Return True iff local FFmpeg reports the libass ``ass`` filter."""
    binary = shutil.which("ffmpeg")
    if not binary:
        return False
    try:
        proc = subprocess.run(
            [binary, "-hide_banner", "-filters"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    return bool(re.search(r"(?m)^\s*[T.S.C.]+\s+ass\s+V->V\b", proc.stdout))


def require_lyrics_backend(mode: str) -> None:
    """Fail closed with ``libass_unavailable`` if ``ass_burnin`` lacks FFmpeg libass."""
    if mode == "ass_burnin" and not has_ffmpeg_libass():
        raise ContractError(
            "FFmpeg 'ass' (libass) filter is unavailable on this host; "
            "use lyrics_overlay.mode='overlay_layer'",
            code="libass_unavailable",
        )


def _find_macos_pingfang() -> list[Path]:
    found: list[Path] = []
    assets_v2 = Path("/System/Library/AssetsV2")
    if assets_v2.is_dir():
        found.extend(sorted(assets_v2.glob("com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc")))
    for legacy in (
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/Supplemental/PingFang.ttc"),
    ):
        if legacy.is_file():
            found.append(legacy)
    return found


def _select_ttc_face_index(font_path: Path, preferred_family: str) -> int:
    """Pick the best sub-face index in a .ttc font collection (e.g., PingFang SC)."""
    if font_path.suffix.lower() != ".ttc":
        return 0
    best_idx = 0
    best_score = -1
    pref_lower = preferred_family.lower()
    for idx in range(16):
        try:
            face = ImageFont.truetype(str(font_path), size=24, index=idx)
            fam, style = face.getname()
        except OSError:
            break
        fam_l = (fam or "").lower()
        style_l = (style or "").lower()
        score = 0
        if pref_lower in fam_l:
            score += 10
        elif "sc" in fam_l or "gb" in fam_l:
            score += 4
        if "medium" in style_l or "semibold" in style_l:
            score += 3
        elif "regular" in style_l:
            score += 2
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _probe_fc_list(family_query: str) -> Path | None:
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return None
    try:
        proc = subprocess.run(
            [fc_list, f":family={family_query}", "file"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        raw = line.split(":", 1)[0].strip()
        if raw:
            p = Path(raw)
            if p.is_file():
                return p
    return None


def resolve_font_spec(
    font_family: str,
    *,
    custom_font_path: Path | None = None,
) -> tuple[Path | None, int, str]:
    """Resolve an allowlisted font family to ``(path, ttc_index, resolved_name)``."""
    if font_family == "CustomAssetFont":
        if custom_font_path is None or not custom_font_path.is_file():
            raise ContractError(
                "CustomAssetFont requires an existing workspace font asset",
                code="font_asset_missing",
            )
        return custom_font_path, 0, custom_font_path.stem

    pingfang_paths = _find_macos_pingfang()
    hiragino_paths = [
        Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
        Path("/Library/Fonts/Hiragino Sans GB.ttc"),
    ]
    stheiti_paths = [
        Path("/System/Library/Fonts/STHeiti Medium.ttc"),
        Path("/System/Library/Fonts/STHeiti Light.ttc"),
    ]
    songti_paths = [
        Path("/System/Library/Fonts/Supplemental/Songti.ttc"),
        Path("/System/Library/Fonts/Songti.ttc"),
    ]
    noto_sans_paths = [
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/Library/Fonts/NotoSansCJKsc-Regular.otf"),
    ]
    noto_serif_paths = [
        Path("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc"),
        Path("/Library/Fonts/NotoSerifCJKsc-Regular.otf"),
    ]
    generic_fallbacks = [
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]

    ordered_groups: dict[str, list[tuple[str, list[Path]]]] = {
        "PingFang SC": [
            ("PingFang SC", pingfang_paths),
            ("Hiragino Sans GB", hiragino_paths),
            ("STHeiti Medium", stheiti_paths),
            ("Songti SC", songti_paths),
            ("Noto Sans CJK SC", noto_sans_paths),
        ],
        "Hiragino Sans GB": [
            ("Hiragino Sans GB", hiragino_paths),
            ("PingFang SC", pingfang_paths),
            ("STHeiti Medium", stheiti_paths),
            ("Songti SC", songti_paths),
        ],
        "STHeiti Medium": [
            ("STHeiti Medium", stheiti_paths),
            ("PingFang SC", pingfang_paths),
            ("Hiragino Sans GB", hiragino_paths),
            ("Songti SC", songti_paths),
        ],
        "Songti SC": [
            ("Songti SC", songti_paths),
            ("PingFang SC", pingfang_paths),
            ("Hiragino Sans GB", hiragino_paths),
            ("STHeiti Medium", stheiti_paths),
        ],
        "Noto Sans CJK SC": [
            ("Noto Sans CJK SC", noto_sans_paths),
            ("PingFang SC", pingfang_paths),
            ("Hiragino Sans GB", hiragino_paths),
            ("STHeiti Medium", stheiti_paths),
        ],
        "Noto Serif CJK SC": [
            ("Noto Serif CJK SC", noto_serif_paths),
            ("Songti SC", songti_paths),
            ("PingFang SC", pingfang_paths),
            ("Hiragino Sans GB", hiragino_paths),
        ],
    }

    for label, paths in ordered_groups.get(font_family, ordered_groups["PingFang SC"]):
        for candidate in paths:
            if candidate.is_file():
                idx = _select_ttc_face_index(candidate, label)
                try:
                    ImageFont.truetype(str(candidate), size=24, index=idx)
                    return candidate, idx, label
                except OSError:
                    continue
        fc_found = _probe_fc_list(label)
        if fc_found is not None:
            idx = _select_ttc_face_index(fc_found, label)
            try:
                ImageFont.truetype(str(fc_found), size=24, index=idx)
                return fc_found, idx, label
            except OSError:
                pass

    for fallback in generic_fallbacks:
        if fallback.is_file():
            try:
                ImageFont.truetype(str(fallback), size=24, index=0)
                return fallback, 0, fallback.stem
            except OSError:
                continue

    return None, 0, "PILDefault"


def _load_font(
    path: Path | None, index: int, size_px: int
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    sz = max(12, int(size_px))
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size=sz, index=index)
        except OSError:
            pass
    return ImageFont.load_default(size=sz)


def _tokenize_bilingual(text: str) -> list[str]:
    """Split text into wrappable tokens: CJK per character, Latin per word."""
    tokens: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    for ch in text:
        if ch.isspace():
            flush()
            if tokens and not tokens[-1].endswith(" "):
                tokens[-1] += " "
        elif _CJK_CHAR_RE.match(ch):
            flush()
            if ch in _NO_BREAK_LEADING_PUNCT and tokens:
                tokens[-1] += ch
            else:
                tokens.append(ch)
        else:
            buf.append(ch)
    flush()
    return tokens


def wrap_bilingual_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width_px: float,
    *,
    stroke_width: int = 0,
    max_lines: int = 4,
) -> list[str]:
    """Wrap CJK/Latin text cleanly within ``max_width_px``."""
    clean = " ".join(text.strip().split())
    if not clean:
        return []
    bbox = draw.textbbox((0, 0), clean, font=font, stroke_width=stroke_width)
    if (bbox[2] - bbox[0]) <= max_width_px:
        return [clean]

    tokens = _tokenize_bilingual(clean)
    rows: list[str] = []
    current = ""
    for tok in tokens:
        candidate = tok.lstrip() if not current else (current + tok)
        cand_stripped = candidate.rstrip()
        w = draw.textbbox((0, 0), cand_stripped, font=font, stroke_width=stroke_width)
        if not current or (w[2] - w[0]) <= max_width_px:
            current = candidate
        else:
            rows.append(current.rstrip())
            current = tok.lstrip()
            if len(rows) >= max_lines - 1:
                # Accumulate remaining text on the last allowed row
                idx = tokens.index(tok) if tok in tokens else 0
                _ = idx
    if current.strip():
        rows.append(current.rstrip())
    # If more than max_lines were emitted, keep them all so caller can measure overflow accurately
    return rows


@dataclass(frozen=True)
class _LaidOutRow:
    text: str
    is_translation: bool
    x: int
    y: int
    width: int
    height: int
    bbox: tuple[int, int, int, int]


@dataclass(frozen=True)
class _LaidOutLine:
    line_id: str
    start_frame: int
    end_frame: int
    rows: tuple[_LaidOutRow, ...]
    union_bbox: tuple[int, int, int, int]
    min_h_ratio: float
    min_v_ratio: float
    overflow: bool


class LyricOverlayEngine:
    """Deterministic Pillow RGBA dynamic lyrics layout & compositing engine."""

    def __init__(
        self,
        *,
        width: int,
        height: int,
        fps: int,
        lyrics_lines: list[dict[str, Any]],
        overlay_spec: dict[str, Any],
        custom_font_path: Path | None = None,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.spec = dict(overlay_spec)
        self.mode = str(self.spec.get("mode", "overlay_layer"))
        require_lyrics_backend(self.mode)

        self.font_path: Path | None = None
        self.font_index = 0
        self.resolved_font_name = "none"
        self.primary_font: ImageFont.FreeTypeFont | ImageFont.ImageFont | None = None
        self.secondary_font: ImageFont.FreeTypeFont | ImageFont.ImageFont | None = None
        self.laid_out: list[_LaidOutLine] = []
        self._static_cache: dict[str, tuple[Image.Image, tuple[int, int, int, int]]] = {}

        if self.mode == "none":
            return

        font_family = str(self.spec.get("font_family", "PingFang SC"))
        self.font_path, self.font_index, self.resolved_font_name = resolve_font_spec(
            font_family, custom_font_path=custom_font_path
        )
        base_size = int(self.spec.get("font_size_px", 48))
        # Adapt gently on 9:16 portrait if user requested desktop size that still respects exact px
        self.font_size_px = base_size
        trans_scale = float(self.spec.get("translation_scale", 0.72))
        self.secondary_size_px = max(14, int(round(base_size * trans_scale)))

        self.primary_font = _load_font(self.font_path, self.font_index, self.font_size_px)
        self.secondary_font = _load_font(self.font_path, self.font_index, self.secondary_size_px)

        smr = self.spec.get("safe_margin_ratio") or {"horizontal": 0.08, "vertical": 0.08}
        self.safe_h = float(smr.get("horizontal", 0.08))
        self.safe_v = float(smr.get("vertical", 0.08))
        self.position = str(self.spec.get("position", "bottom_center"))
        self.animation = str(self.spec.get("animation", "fade"))
        self.bilingual_layout = str(self.spec.get("bilingual_layout", "stacked_below"))

        cols = self.spec.get("colors") or {}
        self.primary_rgb = hex_to_rgb(str(cols.get("primary_hex", "#FFFFFF")))
        self.secondary_rgb = hex_to_rgb(str(cols.get("secondary_hex", "#D6E4FF")))
        self.outline_rgb = hex_to_rgb(str(cols.get("outline_hex", "#0A0E1A")))
        self.outline_width = max(0, int(round(float(cols.get("outline_width_px", 3.0)))))
        self.shadow_opacity = max(0.0, min(1.0, float(cols.get("shadow_opacity", 0.6))))
        self.shadow_offset = max(2, int(round(self.font_size_px * 0.06)))

        self._layout_all(lyrics_lines)

    def _layout_all(self, lyrics_lines: list[dict[str, Any]]) -> None:
        scratch = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        draw = ImageDraw.Draw(scratch)
        assert self.primary_font is not None and self.secondary_font is not None

        # Leave small breathing buffer inside required safe margin so wrapping lands cleanly inside
        margin_px_h = self.width * self.safe_h
        margin_px_v = self.height * self.safe_v
        max_text_w = max(64.0, self.width - 2.0 * (margin_px_h + self.shadow_offset + 6.0))
        row_gap = max(6, int(round(self.font_size_px * 0.22)))
        pair_gap = max(8, int(round(self.font_size_px * 0.30)))

        for line in lyrics_lines:
            text = str(line.get("text", "")).strip()
            translation = line.get("translation")
            trans_text = str(translation).strip() if isinstance(translation, str) and translation.strip() else None
            if not text:
                continue

            blocks: list[tuple[bool, list[str]]] = []
            if self.bilingual_layout == "none" or not trans_text:
                blocks.append((False, wrap_bilingual_text(draw, text, self.primary_font, max_text_w, stroke_width=self.outline_width)))
            elif self.bilingual_layout == "stacked_above":
                blocks.append((True, wrap_bilingual_text(draw, trans_text, self.secondary_font, max_text_w, stroke_width=max(0, self.outline_width - 1))))
                blocks.append((False, wrap_bilingual_text(draw, text, self.primary_font, max_text_w, stroke_width=self.outline_width)))
            elif self.bilingual_layout == "side_by_side":
                combined = f"{text}  |  {trans_text}"
                blocks.append((False, wrap_bilingual_text(draw, combined, self.primary_font, max_text_w, stroke_width=self.outline_width)))
            else:  # stacked_below
                blocks.append((False, wrap_bilingual_text(draw, text, self.primary_font, max_text_w, stroke_width=self.outline_width)))
                blocks.append((True, wrap_bilingual_text(draw, trans_text, self.secondary_font, max_text_w, stroke_width=max(0, self.outline_width - 1))))

            # Measure each row
            measured: list[tuple[bool, str, int, int, tuple[int, int, int, int]]] = []
            for is_tr, rows in blocks:
                font = self.secondary_font if is_tr else self.primary_font
                sw = max(0, self.outline_width - 1) if is_tr else self.outline_width
                for r in rows:
                    bb = draw.textbbox((0, 0), r, font=font, stroke_width=sw)
                    rw = bb[2] - bb[0]
                    rh = bb[3] - bb[1]
                    measured.append((is_tr, r, rw, rh, bb))

            if not measured:
                continue

            total_h = 0
            for idx, (is_tr, _, _, rh, _) in enumerate(measured):
                total_h += rh
                if idx > 0:
                    prev_tr = measured[idx - 1][0]
                    total_h += pair_gap if prev_tr != is_tr else row_gap

            # Anchor vertical placement strictly inside vertical safe margin
            if self.position == "top_center":
                top_y = int(round(margin_px_v + self.height * 0.02))
            elif self.position == "middle_center":
                top_y = int(round((self.height - total_h) * 0.5))
            elif self.position == "lower_third":
                target_bottom = int(round(self.height * (1.0 - max(self.safe_v + 0.04, 0.16))))
                top_y = target_bottom - total_h
            else:  # bottom_center
                target_bottom = int(round(self.height - margin_px_v - self.shadow_offset - 8))
                top_y = target_bottom - total_h

            # Clamp within vertical safe bounds unless block itself exceeds safe height
            min_top = int(math.ceil(margin_px_v))
            max_top = int(math.floor(self.height - margin_px_v - total_h - self.shadow_offset))
            if max_top >= min_top:
                top_y = max(min_top, min(max_top, top_y))

            laid_rows: list[_LaidOutRow] = []
            cur_y = top_y
            ux0, uy0, ux1, uy1 = self.width, self.height, 0, 0
            for idx, (is_tr, r_text, rw, rh, bb) in enumerate(measured):
                if idx > 0:
                    prev_tr = measured[idx - 1][0]
                    cur_y += pair_gap if prev_tr != is_tr else row_gap
                # Position so actual rendered ink left/top aligns symmetrically
                draw_x = int(round((self.width - rw) * 0.5 - bb[0]))
                draw_y = int(round(cur_y - bb[1]))
                rx0 = draw_x + bb[0]
                ry0 = draw_y + bb[1]
                rx1 = draw_x + bb[2] + (self.shadow_offset if self.shadow_opacity > 0 else 0)
                ry1 = draw_y + bb[3] + (self.shadow_offset if self.shadow_opacity > 0 else 0)
                laid_rows.append(
                    _LaidOutRow(
                        text=r_text,
                        is_translation=is_tr,
                        x=draw_x,
                        y=draw_y,
                        width=rw,
                        height=rh,
                        bbox=(rx0, ry0, rx1, ry1),
                    )
                )
                ux0 = min(ux0, rx0)
                uy0 = min(uy0, ry0)
                ux1 = max(ux1, rx1)
                uy1 = max(uy1, ry1)
                cur_y += rh

            h_margin = min(ux0, self.width - ux1) / float(self.width)
            v_margin = min(uy0, self.height - uy1) / float(self.height)
            clamped_h = max(0.0, min(0.5, round(h_margin, 4)))
            clamped_v = max(0.0, min(0.5, round(v_margin, 4)))
            overflow = (h_margin + 1e-6 < self.safe_h) or (v_margin + 1e-6 < self.safe_v)
            self.laid_out.append(
                _LaidOutLine(
                    line_id=str(line["id"]),
                    start_frame=int(line["start_frame"]),
                    end_frame=int(line["end_frame"]),
                    rows=tuple(laid_rows),
                    union_bbox=(ux0, uy0, ux1, uy1),
                    min_h_ratio=clamped_h,
                    min_v_ratio=clamped_v,
                    overflow=overflow,
                )
            )

    def evaluate_safe_margins(self) -> dict[str, Any]:
        """Return exact ``qa.lyric_safe_margin`` report dict for receipt emission."""
        if self.mode == "none":
            return {
                "checked": False,
                "mode": "none",
                "pass": None,
                "min_horizontal_margin_ratio": None,
                "min_vertical_margin_ratio": None,
                "overflow_line_ids": [],
            }
        if not self.laid_out:
            return {
                "checked": True,
                "mode": self.mode,
                "pass": True,
                "min_horizontal_margin_ratio": 0.5,
                "min_vertical_margin_ratio": 0.5,
                "overflow_line_ids": [],
            }
        min_h = min(item.min_h_ratio for item in self.laid_out)
        min_v = min(item.min_v_ratio for item in self.laid_out)
        overflow_ids = [item.line_id for item in self.laid_out if item.overflow]
        return {
            "checked": True,
            "mode": self.mode,
            "pass": len(overflow_ids) == 0,
            "min_horizontal_margin_ratio": round(min_h, 4),
            "min_vertical_margin_ratio": round(min_v, 4),
            "overflow_line_ids": overflow_ids,
        }

    def _active_lines(self, frame_idx: int) -> list[_LaidOutLine]:
        return [
            item
            for item in self.laid_out
            if item.start_frame <= frame_idx < item.end_frame
        ]

    def _render_line_patch(
        self,
        item: _LaidOutLine,
        frame_idx: int,
    ) -> tuple[Image.Image, tuple[int, int, int, int]]:
        """Render a tight Pillow RGBA patch for one lyric line at ``frame_idx``."""
        assert self.primary_font is not None and self.secondary_font is not None
        dur = max(1, item.end_frame - item.start_frame)
        local = frame_idx - item.start_frame
        progress = local / float(max(1, dur - 1)) if dur > 1 else 1.0

        # Compute animation state
        alpha_mul = 1.0
        dy_shift = 0
        karaoke_u = 1.0
        typewriter_u = 1.0
        scale_pop = 1.0
        fade_frames = max(1, min(6, dur // 4))
        is_steady = False

        if self.animation == "none":
            is_steady = True
        elif self.animation == "fade":
            if local < fade_frames:
                alpha_mul = smoothstep((local + 1) / float(fade_frames + 1))
            elif local >= dur - fade_frames:
                alpha_mul = smoothstep((dur - local) / float(fade_frames + 1))
            else:
                is_steady = True
        elif self.animation == "slide_up":
            if local < fade_frames:
                u = smoothstep((local + 1) / float(fade_frames + 1))
                alpha_mul = u
                dy_shift = int(round((1.0 - u) * self.font_size_px * 0.45))
            elif local >= dur - fade_frames:
                alpha_mul = smoothstep((dur - local) / float(fade_frames + 1))
            else:
                is_steady = True
        elif self.animation == "karaoke_fill":
            karaoke_u = smoothstep(min(1.0, progress * 1.15))
            if local < fade_frames:
                alpha_mul = smoothstep((local + 1) / float(fade_frames + 1))
        elif self.animation == "word_pop":
            if local < fade_frames:
                u = smoothstep((local + 1) / float(fade_frames + 1))
                alpha_mul = u
                scale_pop = 0.92 + 0.08 * u
            else:
                is_steady = True
        elif self.animation == "typewriter":
            typewriter_u = min(1.0, max(0.08, progress * 1.35))

        if is_steady and item.line_id in self._static_cache:
            return self._static_cache[item.line_id]

        pad = max(12, self.outline_width * 2 + self.shadow_offset + 8)
        ux0, uy0, ux1, uy1 = item.union_bbox
        px0 = max(0, ux0 - pad)
        py0 = max(0, uy0 - pad + dy_shift)
        px1 = min(self.width, ux1 + pad)
        py1 = min(self.height, uy1 + pad + dy_shift)
        pw = max(2, px1 - px0)
        ph = max(2, py1 - py0)

        patch = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        draw = ImageDraw.Draw(patch, "RGBA")
        main_alpha = int(round(255 * alpha_mul))
        shadow_alpha = int(round(255 * self.shadow_opacity * alpha_mul))

        # Subtle dark backdrop pill behind bilingual lyrics for crisp contrast
        bg_alpha = int(round(92 * alpha_mul))
        if bg_alpha > 4:
            draw.rounded_rectangle(
                (0, 0, pw - 1, ph - 1),
                radius=max(10, self.font_size_px // 3),
                fill=(8, 12, 24, bg_alpha),
            )

        for row in item.rows:
            font = self.secondary_font if row.is_translation else self.primary_font
            sw = max(0, self.outline_width - 1) if row.is_translation else self.outline_width
            rgb = self.secondary_rgb if row.is_translation else self.primary_rgb
            text = row.text
            if self.animation == "typewriter" and not row.is_translation:
                n_chars = max(1, int(math.ceil(len(text) * typewriter_u)))
                text = text[:n_chars]

            rx = row.x - px0
            ry = row.y + dy_shift - py0

            if shadow_alpha > 0:
                draw.text(
                    (rx + self.shadow_offset, ry + self.shadow_offset),
                    text,
                    font=font,
                    fill=(0, 0, 0, shadow_alpha),
                    stroke_width=sw,
                    stroke_fill=(0, 0, 0, shadow_alpha) if sw > 0 else None,
                )

            if self.animation == "karaoke_fill" and not row.is_translation:
                # Base unhighlighted text in secondary color, swept left-to-right by primary color
                base_layer = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
                ImageDraw.Draw(base_layer, "RGBA").text(
                    (rx, ry),
                    text,
                    font=font,
                    fill=(*self.secondary_rgb, main_alpha),
                    stroke_width=sw,
                    stroke_fill=(*self.outline_rgb, main_alpha) if sw > 0 else None,
                )
                hi_layer = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
                ImageDraw.Draw(hi_layer, "RGBA").text(
                    (rx, ry),
                    text,
                    font=font,
                    fill=(*self.primary_rgb, main_alpha),
                    stroke_width=sw,
                    stroke_fill=(*self.outline_rgb, main_alpha) if sw > 0 else None,
                )
                split_x = max(0, min(pw, int(round((row.bbox[0] - px0) + row.width * karaoke_u))))
                if split_x > 0:
                    hi_crop = hi_layer.crop((0, 0, split_x, ph))
                    base_layer.paste(hi_crop, (0, 0))
                patch = Image.alpha_composite(patch, base_layer)
                draw = ImageDraw.Draw(patch, "RGBA")
            else:
                draw.text(
                    (rx, ry),
                    text,
                    font=font,
                    fill=(*rgb, main_alpha),
                    stroke_width=sw,
                    stroke_fill=(*self.outline_rgb, main_alpha) if sw > 0 else None,
                )

        if scale_pop != 1.0 and pw > 8 and ph > 8:
            nw = max(2, int(round(pw * scale_pop)))
            nh = max(2, int(round(ph * scale_pop)))
            scaled = patch.resize((nw, nh), Image.Resampling.BILINEAR)
            canvas = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            canvas.paste(scaled, ((pw - nw) // 2, (ph - nh) // 2))
            patch = canvas

        result = (patch, (px0, py0, px1, py1))
        if is_steady:
            self._static_cache[item.line_id] = result
        return result

    def render_full_rgba_frame(self, frame_idx: int) -> Image.Image:
        """Render a full-canvas (W x H) RGBA Pillow overlay image for ``frame_idx``."""
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        if self.mode == "none":
            return canvas
        for item in self._active_lines(frame_idx):
            patch, (px0, py0, _, _) = self._render_line_patch(item, frame_idx)
            canvas.alpha_composite(patch, dest=(px0, py0))
        return canvas

    def composite_on_rgb(self, rgb: np.ndarray, frame_idx: int) -> np.ndarray:
        """Composite active Pillow RGBA lyrics cleanly onto an RGB uint8 (H, W, 3) frame."""
        if self.mode == "none":
            return rgb
        active = self._active_lines(frame_idx)
        if not active:
            return rgb
        out = rgb.copy()
        for item in active:
            patch, (px0, py0, px1, py1) = self._render_line_patch(item, frame_idx)
            rgba = np.asarray(patch, dtype=np.float32)
            alpha = rgba[:, :, 3:4] / 255.0
            fg = rgba[:, :, :3]
            bg = out[py0:py1, px0:px1, :].astype(np.float32)
            blended = fg * alpha + bg * (1.0 - alpha)
            out[py0:py1, px0:px1, :] = np.clip(blended, 0.0, 255.0).astype(np.uint8)
        return out
