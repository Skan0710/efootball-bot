"""Pillow-based image rendering utilities for FC 27 player cards and analytics charts."""

from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from models import MatchRecord, MatchResult, PlayerStat, canonicalize_player_name, parse_players_from_team_param


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Loads a TrueType font cleanly across Windows and Linux environments."""
    candidates = (
        [
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\calibrib.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\calibri.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _resolve_default_pfp_dir() -> Path:
    """Returns the pfp directory path, resolving root or local location."""
    root_pfp = Path(__file__).resolve().parent.parent / "pfp"
    if root_pfp.exists() and root_pfp.is_dir():
        return root_pfp
    return Path(__file__).resolve().parent / "pfp"


def _find_player_pfp(player_name: str, pfp_dir: Optional[Path] = None) -> Optional[Path]:
    """Locates an avatar image for the player in the pfp directory if present.

    Searches for exact name, lowercase name, canonical name, and alias variants.
    """
    directory = pfp_dir or _resolve_default_pfp_dir()
    if not directory.exists() or not directory.is_dir():
        return None

    raw = player_name.strip()
    canonical = canonicalize_player_name(raw)

    keys = {
        raw.lower(),
        canonical.lower(),
    }
    if canonical.lower() == "lilly":
        keys.add("maple")

    for file_path in directory.iterdir():
        if not file_path.is_file():
            continue
        stem = file_path.stem.strip().lower()
        if stem in keys:
            return file_path

    # Fallback to prefix matching (e.g. 'suribg' matching 'suri')
    for file_path in directory.iterdir():
        if not file_path.is_file():
            continue
        stem = file_path.stem.strip().lower()
        if any(stem.startswith(k) or k.startswith(stem) for k in keys if len(stem) >= 3):
            return file_path

    return None


def _find_team_logo(pfp_dir: Optional[Path] = None) -> Optional[Path]:
    """Locates the club crest / team logo in the pfp directory if present."""
    directory = pfp_dir or _resolve_default_pfp_dir()
    if not directory.exists() or not directory.is_dir():
        return None
    for name in ["teamlogo.jpg", "teamlogo.png", "teamlogo.jpeg", "team_logo.png", "team_logo.jpg", "logo.png", "logo.jpg"]:
        p = directory / name
        if p.exists() and p.is_file():
            return p
    return None


def _card_theme(rating: int, is_tribute: bool = False, card_type: Optional[str] = None) -> Dict[str, Tuple[int, int, int]]:
    """Selects the card palette from the card edition, or from the OVR tier for base cards.

    Base tiers: 95+ TOTY Icon, 90-94 Elite, 85-89 Gold, 80-84 Silver, below 80 Bronze.
    """
    clean_type = (card_type or "").strip().upper()
    if clean_type in ("TOTW", "POTW"):
        # EA FC 27 Team of the Week In-Form (Deep Charcoal Onyx with Neon Gold Border)
        return {
            "bg_top": (22, 22, 28),
            "bg_bot": (10, 10, 14),
            "accent": (245, 197, 24),
            "accent_soft": (88, 72, 22),
            "text": (255, 230, 130),
            "subtext": (220, 195, 130),
            "divider": (210, 168, 30),
            "tier_label": "TEAM OF THE WEEK",
        }
    if clean_type == "POTM":
        # EA FC 27 Player of the Month (Deep Plum Violet & Royal Gold)
        return {
            "bg_top": (46, 12, 68),
            "bg_bot": (20, 5, 32),
            "accent": (255, 215, 0),
            "accent_soft": (125, 42, 155),
            "text": (255, 238, 165),
            "subtext": (225, 190, 225),
            "divider": (225, 175, 45),
            "tier_label": "PLAYER OF THE MONTH",
        }
    if clean_type == "CHAMPION":
        # Monthly season champion (Crimson Black & Trophy Gold)
        return {
            "bg_top": (92, 10, 18),
            "bg_bot": (24, 4, 6),
            "accent": (255, 204, 64),
            "accent_soft": (150, 30, 36),
            "text": (255, 236, 170),
            "subtext": (240, 200, 160),
            "divider": (230, 170, 50),
            "tier_label": "SEASON CHAMPION",
        }

    if is_tribute or rating >= 95:
        # Icon / TOTY Royal Gold
        return {
            "bg_top": (16, 26, 62),
            "bg_bot": (8, 13, 36),
            "accent": (236, 193, 92),
            "accent_soft": (62, 86, 158),
            "text": (250, 232, 178),
            "subtext": (210, 198, 162),
            "divider": (212, 168, 72),
            "tier_label": "TRIBUTE ICON" if is_tribute else "TOTY ICON",
        }
    if rating >= 90:
        # Elite (Deep Teal & Ice)
        return {
            "bg_top": (14, 70, 78),
            "bg_bot": (4, 24, 30),
            "accent": (120, 240, 220),
            "accent_soft": (30, 120, 128),
            "text": (225, 255, 250),
            "subtext": (170, 225, 218),
            "divider": (80, 200, 190),
            "tier_label": "ELITE",
        }
    if rating >= 85:
        # Gold Rare
        return {
            "bg_top": (228, 189, 96),
            "bg_bot": (152, 114, 38),
            "accent": (255, 240, 178),
            "accent_soft": (196, 154, 62),
            "text": (38, 28, 12),
            "subtext": (64, 48, 20),
            "divider": (112, 82, 26),
            "tier_label": "GOLD RARE",
        }
    if rating >= 80:
        # Silver Rare
        return {
            "bg_top": (205, 214, 224),
            "bg_bot": (124, 135, 148),
            "accent": (244, 248, 252),
            "accent_soft": (164, 176, 189),
            "text": (26, 32, 42),
            "subtext": (52, 62, 74),
            "divider": (96, 108, 122),
            "tier_label": "SILVER RARE",
        }
    # Bronze Rare
    return {
        "bg_top": (196, 138, 94),
        "bg_bot": (124, 76, 46),
        "accent": (244, 202, 168),
        "accent_soft": (160, 106, 68),
        "text": (36, 20, 12),
        "subtext": (66, 40, 26),
        "divider": (102, 62, 36),
        "tier_label": "BRONZE RARE",
    }


def _lerp_color(
    c1: Tuple[int, int, int],
    c2: Tuple[int, int, int],
    t: float,
) -> Tuple[int, int, int]:
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


FORM_DOT_COLORS = {
    "W": (46, 204, 113),
    "D": (241, 196, 15),
    "L": (231, 76, 60),
}


def render_fc27_card(card: dict) -> io.BytesIO:
    """Renders an FC 27 Ultimate Team-style PNG card into an in-memory PNG buffer."""
    width, height = 460, 660
    theme = _card_theme(
        int(card["rating"]),
        is_tribute=bool(card.get("is_tribute")),
        card_type=card.get("card_type"),
    )

    # Outer shield silhouette points (classic UT / FC 27 card shape)
    shield_outer = [
        (48, 36),
        (115, 20),
        (width // 2, 14),
        (width - 115, 20),
        (width - 48, 36),
        (width - 28, 72),
        (width - 28, 515),
        (width - 60, 575),
        (width // 2, 642),
        (60, 575),
        (28, 515),
        (28, 72),
    ]
    shield_inner = [
        (56, 46),
        (118, 31),
        (width // 2, 25),
        (width - 118, 31),
        (width - 56, 46),
        (width - 39, 78),
        (width - 39, 510),
        (width - 68, 566),
        (width // 2, 628),
        (68, 566),
        (39, 510),
        (39, 78),
    ]

    # Paint gradient layer clipped to shield mask
    mask = Image.new("L", (width, height), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.polygon(shield_outer, fill=255)

    gradient = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    grad_draw = ImageDraw.Draw(gradient)
    for y in range(height):
        t = y / max(height - 1, 1)
        col = _lerp_color(theme["bg_top"], theme["bg_bot"], t)
        grad_draw.line([(0, y), (width, y)], fill=(*col, 255))

    # Subtle diagonal sheen rays inside card
    sheen = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sheen_draw = ImageDraw.Draw(sheen)
    sheen_col = (*theme["accent_soft"], 55)
    sheen_draw.polygon([(20, 140), (260, 18), (340, 18), (60, 220)], fill=sheen_col)
    sheen_draw.polygon([(140, 390), (440, 110), (440, 195), (210, 420)], fill=sheen_col)
    gradient = Image.alpha_composite(gradient, sheen)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.paste(gradient, (0, 0), mask)
    draw = ImageDraw.Draw(canvas)

    # Outer & inner metallic card borders
    draw.polygon(shield_outer, outline=(*theme["accent"], 255), width=6)
    draw.polygon(shield_inner, outline=(*theme["divider"], 200), width=2)

    # Fonts
    font_ovr = _load_font(60, bold=True)
    font_pos = _load_font(26, bold=True)
    font_tier = _load_font(14, bold=True)
    font_name = _load_font(36, bold=True)
    font_stat_val = _load_font(30, bold=True)
    font_stat_lbl = _load_font(24, bold=False)
    font_footer = _load_font(16, bold=True)
    font_footer_small = _load_font(14, bold=True)

    # Top-left Rating & Position column
    col_x = 98
    ovr_text = str(card["rating"])
    draw.text((col_x, 82), ovr_text, font=font_ovr, fill=theme["text"], anchor="mm")
    draw.line([(col_x - 30, 120), (col_x + 30, 120)], fill=theme["divider"], width=2)
    draw.text((col_x, 142), str(card["position"]), font=font_pos, fill=theme["text"], anchor="mm")
    draw.line([(col_x - 24, 162), (col_x + 24, 162)], fill=theme["divider"], width=1)

    # Team crest under the position
    logo_path = _find_team_logo()
    logo_y = 204
    badge_size = 54
    half_badge = badge_size // 2
    b_x0, b_y0 = col_x - half_badge, logo_y - half_badge
    b_x1, b_y1 = col_x + half_badge, logo_y + half_badge
    draw.rounded_rectangle(
        [(b_x0 - 3, b_y0 - 3), (b_x1 + 3, b_y1 + 3)],
        radius=8,
        fill=(*theme["bg_bot"], 235),
        outline=(*theme["accent"], 220),
        width=2,
    )

    rendered_logo = False
    if logo_path:
        try:
            with Image.open(logo_path) as logo_img:
                logo_rgba = logo_img.convert("RGBA")
                lw, lh = logo_rgba.size
                scale = min(badge_size / max(lw, 1), badge_size / max(lh, 1))
                nlw = max(1, int(round(lw * scale)))
                nlh = max(1, int(round(lh * scale)))
                resized_logo = logo_rgba.resize((nlw, nlh), Image.Resampling.LANCZOS)
                canvas.paste(resized_logo, (b_x0 + (badge_size - nlw) // 2, b_y0 + (badge_size - nlh) // 2), mask=resized_logo)
                rendered_logo = True
        except Exception:
            rendered_logo = False

    if not rendered_logo:
        draw.text((col_x, logo_y), "FC", font=_load_font(16, bold=True), fill=theme["subtext"], anchor="mm")

    # Large player photo on the right, fitted without cropping
    x0, y0, x1, y1 = 164, 58, 396, 290
    box_w, box_h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    draw.rectangle(
        [(x0 - 5, y0 - 5), (x1 + 5, y1 + 5)],
        fill=(*theme["accent_soft"], 70),
        outline=(*theme["accent"], 220),
        width=3,
    )
    draw.rectangle([(x0, y0), (x1, y1)], fill=(*theme["bg_bot"], 240))

    pfp_path = _find_player_pfp(str(card["player"]))
    rendered_pfp = False
    if pfp_path:
        try:
            with Image.open(pfp_path) as pfp_img:
                pfp_rgba = pfp_img.convert("RGBA")
                w, h = pfp_rgba.size
                scale = min(box_w / max(w, 1), box_h / max(h, 1))
                new_w = max(1, int(round(w * scale)))
                new_h = max(1, int(round(h * scale)))
                resized = pfp_rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)
                canvas.paste(resized, (x0 + (box_w - new_w) // 2, y0 + (box_h - new_h) // 2), mask=resized)
                rendered_pfp = True
        except Exception:
            rendered_pfp = False

    if not rendered_pfp:
        # Stylized footballer shoulders & head silhouette fallback
        draw.ellipse([(cx - 34, cy - 62), (cx + 34, cy + 6)], fill=theme["accent"])
        draw.chord([(cx - 72, cy + 10), (cx + 72, cy + 118)], start=180, end=360, fill=theme["accent"])
        initials = "".join(ch for ch in str(card["player"])[:2]).upper() or "FC"
        draw.text((cx, cy + 50), initials, font=_load_font(26, bold=True), fill=theme["bg_bot"], anchor="mm")
    draw.rectangle([(x0, y0), (x1, y1)], outline=(*theme["divider"], 220), width=2)

    # Tier ribbon across the bottom edge of the photo
    tier_text = str(card.get("tier_label") or theme["tier_label"])
    tier_w = int(draw.textlength(tier_text, font=font_tier)) + 26
    draw.rounded_rectangle(
        [(cx - tier_w // 2, y1 - 12), (cx + tier_w // 2, y1 + 12)],
        radius=12,
        fill=(18, 18, 22, 235),
        outline=(*theme["accent"], 255),
        width=2,
    )
    draw.text((cx, y1), tier_text, font=font_tier, fill=theme["accent"], anchor="mm")

    # Name Plate
    name_y = 334
    draw.line([(68, name_y - 24), (width - 68, name_y - 24)], fill=theme["divider"], width=2)
    player_label = str(card["player"]).upper()
    if len(player_label) > 12:
        font_name = _load_font(30, bold=True)
    draw.text((width // 2, name_y), player_label, font=font_name, fill=theme["text"], anchor="mm")
    draw.line([(68, name_y + 24), (width - 68, name_y + 24)], fill=theme["divider"], width=3)

    # Last five results, oldest on the left (display only)
    form = [str(f).upper() for f in (card.get("recent_form") or [])][-5:]
    if not card.get("is_tribute") and "recent_form" in card:
        dot_y, gap, radius = 380, 26, 8
        first_x = width // 2 - 2 * gap + 18
        draw.text((first_x - 22, dot_y), "LAST 5", font=_load_font(13, bold=True), fill=theme["subtext"], anchor="rm")
        slots = [None] * (5 - len(form)) + form
        for i, outcome in enumerate(slots):
            dx = first_x + i * gap
            box = [(dx - radius, dot_y - radius), (dx + radius, dot_y + radius)]
            if outcome in FORM_DOT_COLORS:
                draw.ellipse(box, fill=FORM_DOT_COLORS[outcome], outline=(20, 20, 20), width=2)
                draw.text((dx, dot_y), outcome, font=_load_font(10, bold=True), fill=(255, 255, 255), anchor="mm")
            else:
                draw.ellipse(box, outline=(*theme["divider"], 200), width=2)

    # 6 Core FC 27 Stats in 2 balanced columns (Outfield vs Goalkeeper)
    is_gk = str(card.get("position", "")).upper() == "GK"
    if is_gk:
        left_stats = [
            (int(card.get("div", card.get("diving", 99))), "DIV"),
            (int(card.get("han", card.get("handling", 99))), "HAN"),
            (int(card.get("kic", card.get("kicking", 99))), "KIC"),
        ]
        right_stats = [
            (int(card.get("ref", card.get("reflexes", 99))), "REF"),
            (int(card.get("spe", card.get("speed", 99))), "SPE"),
            (int(card.get("pos", card.get("positioning", 99))), "POS"),
        ]
    else:
        left_stats = [
            (card["pace"], "PAC"),
            (card["shooting"], "SHO"),
            (card["passing"], "PAS"),
        ]
        right_stats = [
            (card["dribbling"], "DRI"),
            (card["defending"], "DEF"),
            (card["physical"], "PHY"),
        ]

    start_y = 422
    row_gap = 42
    for idx, (val, lbl) in enumerate(left_stats):
        y = start_y + idx * row_gap
        draw.text((134, y), f"{val:02d}", font=font_stat_val, fill=theme["text"], anchor="rm")
        draw.text((146, y + 1), lbl, font=font_stat_lbl, fill=theme["subtext"], anchor="lm")

    draw.line([(width // 2, start_y - 18), (width // 2, start_y + 2 * row_gap + 16)], fill=theme["divider"], width=2)

    for idx, (val, lbl) in enumerate(right_stats):
        y = start_y + idx * row_gap
        draw.text((294, y), f"{val:02d}", font=font_stat_val, fill=theme["text"], anchor="rm")
        draw.text((306, y + 1), lbl, font=font_stat_lbl, fill=theme["subtext"], anchor="lm")

    # Bottom career summary, kept clear of the narrowing tip and in full-contrast text
    draw.line([(106, 530), (width - 106, 530)], fill=theme["divider"], width=2)
    if card.get("is_tribute") or (is_gk and str(card.get("player", "")).lower() == "harold"):
        line_1 = "LEGENDARY GOALKEEPER • TRIBUTE SPECIAL"
        line_2 = "HALL OF FAME #1 • UNRIVALLED GUARDIAN"
    else:
        line_1 = f"{card['matches_played']} MP  •  {card['goals']}G  •  {card['assists']}A  •  {card['win_rate']:.0f}% WR"
        line_2 = f"{card['clean_sheets']} CLEAN SHEETS  •  {card['goals_conceded']} CONCEDED"
    draw.text((width // 2, 552), line_1, font=font_footer, fill=theme["text"], anchor="mm")
    draw.text((width // 2, 577), line_2, font=font_footer_small, fill=theme["text"], anchor="mm")

    out = io.BytesIO()
    canvas.save(out, format="PNG")
    out.seek(0)
    return out


def _gif_bytes(frames: List[Image.Image], durations: List[int], colors: int = 192) -> io.BytesIO:
    """Encodes RGB frames as a GIF that plays once and rests on the last frame."""
    paletted = [
        f.convert("RGB").quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        for f in frames
    ]
    out = io.BytesIO()
    paletted[0].save(out, format="GIF", save_all=True, append_images=paletted[1:], duration=durations, disposal=1)
    out.seek(0)
    return out


def _glow_background(size: Tuple[int, int], glow: Tuple[int, int, int]) -> Image.Image:
    width, height = size
    bg = Image.new("RGB", size, (10, 11, 16))
    halo = Image.new("L", size, 0)
    ImageDraw.Draw(halo).ellipse([(width * 0.1, height * 0.12), (width * 0.9, height * 0.88)], fill=110)
    halo = halo.filter(ImageFilter.GaussianBlur(radius=min(width, height) // 7))
    bg.paste(Image.new("RGB", size, glow), (0, 0), halo)
    return bg


def render_card_reveal_gif(card: dict) -> io.BytesIO:
    """Animated reveal: the card rises out of the dark, then a light sweep crosses it."""
    card_img = Image.open(render_fc27_card(card)).convert("RGBA")
    cw, ch = card_img.size
    size = (cw + 60, ch + 40)
    theme = _card_theme(int(card["rating"]), is_tribute=bool(card.get("is_tribute")), card_type=card.get("card_type"))
    bg = _glow_background(size, theme["accent"])
    alpha = card_img.getchannel("A")

    def _place(img: Image.Image, base: Image.Image) -> Image.Image:
        frame = base.copy()
        frame.paste(img, ((size[0] - img.width) // 2, (size[1] - img.height) // 2), img)
        return frame

    frames: List[Image.Image] = []
    durations: List[int] = []

    # Phase 1: rise from small and dark, with the glow fading in
    dark_bg = Image.new("RGB", size, (10, 11, 16))
    steps = 10
    for i in range(steps):
        t = (i + 1) / steps
        ease = 1 - (1 - t) ** 3
        scale = 0.55 + 0.45 * ease
        img = card_img.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.Resampling.LANCZOS)
        rgb = ImageEnhance.Brightness(img.convert("RGB")).enhance(0.1 + 0.9 * ease)
        rgb.putalpha(img.getchannel("A"))
        frames.append(_place(rgb, Image.blend(dark_bg, bg, ease)))
        durations.append(70)

    # Phase 2: a soft diagonal light sweep across the card
    sweep_steps = 9
    for i in range(sweep_steps):
        band = Image.new("L", (cw, ch), 0)
        pos = -160 + (cw + 320) * i / (sweep_steps - 1)
        ImageDraw.Draw(band).polygon([(pos, 0), (pos + 70, 0), (pos - 90, ch), (pos - 160, ch)], fill=150)
        band = ImageChops.multiply(band.filter(ImageFilter.GaussianBlur(14)), alpha)
        shined = card_img.copy()
        shined.paste(Image.new("RGBA", (cw, ch), (255, 255, 255, 255)), (0, 0), band)
        shined.putalpha(alpha)
        frames.append(_place(shined, bg))
        durations.append(55)

    frames.append(_place(card_img, bg))
    durations.append(4000)
    return _gif_bytes(frames, durations)


def _wrap_text(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, max_width: int, draw: ImageDraw.ImageDraw) -> List[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


WRAPPED_PALETTES = [
    ((84, 22, 140), (24, 6, 46), (255, 120, 200)),
    ((14, 92, 120), (4, 26, 40), (120, 240, 220)),
    ((150, 60, 10), (46, 14, 4), (255, 200, 90)),
    ((20, 110, 60), (4, 34, 18), (170, 255, 140)),
    ((140, 18, 40), (40, 4, 12), (255, 150, 120)),
    ((30, 40, 130), (8, 10, 40), (150, 190, 255)),
]


def _wrapped_slides(w: dict) -> List[Tuple[str, str, List[str]]]:
    """(kicker, headline, detail lines) for each Wrapped slide."""
    slides = [("SEASON WRAPPED", str(w["player"]).upper(), [w["season_label"], "Here's how your season went."])]
    slides.append((
        "YOU PLAYED",
        f"{w['matches_played']} MATCHES",
        [f"{w['wins']}W · {w['draws']}D · {w['losses']}L", f"{w['win_rate']:.0f}% win rate"],
    ))
    extras = []
    if w["hattricks"]:
        extras.append(f"{w['hattricks']} hat-trick{'s' if w['hattricks'] != 1 else ''}")
    if w["clean_sheets"]:
        extras.append(f"{w['clean_sheets']} clean sheet{'s' if w['clean_sheets'] != 1 else ''}")
    slides.append(("GOALS + ASSISTS", f"{w['goals']} + {w['assists']}", [f"{w['goals']} goals, {w['assists']} assists"] + extras))
    best = w["best_match"]
    verb = {"W": "Won", "L": "Lost", "D": "Drew"}[best["outcome"]]
    slides.append(("YOUR BEST MATCH", f"{best['goals']}G {best['assists']}A", [f"{verb} {best['scoreline']}", best["date"]]))
    partner_lines: List[str] = []
    headline = "SOLO ACT"
    if w["partner"]:
        p = w["partner"]
        headline = str(p["player"]).upper()
        partner_lines.append(f"{p['wins']} wins in {p['matches']} matches together")
    if w["nemesis"]:
        n = w["nemesis"]
        partner_lines.append(f"Nemesis: {n['player']} beat you {n['losses']} time{'s' if n['losses'] != 1 else ''}")
    slides.append(("PARTNER IN CRIME", headline, partner_lines or ["No regular partner this season."]))
    rank = f"#{w['rank']} OF {w['ranked_players']}" if w["rank"] else "UNRANKED"
    motm = w["motm_awards"]
    slides.append(("SEASON FINISH", rank, [f"{motm} Man of the Match award{'s' if motm != 1 else ''}", "See you next season!"]))
    return slides


def render_wrapped_gif(wrapped: dict) -> io.BytesIO:
    """Animated slideshow of a player's season, one stat per slide."""
    slides = _wrapped_slides(wrapped)
    return render_slideshow_gif(slides, [str(wrapped["player"])] + [None] * (len(slides) - 1))


def render_slideshow_gif(slides: List[Tuple[str, str, List[str]]], photos: List[Optional[str]]) -> io.BytesIO:
    """(kicker, headline, detail lines) slides; `photos` names the player pictured on each, or None."""
    size = (540, 540)
    font_kicker = _load_font(24, bold=True)
    font_detail = _load_font(24, bold=False)
    frames: List[Image.Image] = []
    durations: List[int] = []
    black = Image.new("RGB", size, (0, 0, 0))

    for idx, (kicker, headline, details) in enumerate(slides):
        top, bottom, accent = WRAPPED_PALETTES[idx % len(WRAPPED_PALETTES)]
        slide = Image.new("RGB", size)
        draw = ImageDraw.Draw(slide)
        for y in range(size[1]):
            draw.line([(0, y), (size[0], y)], fill=_lerp_color(top, bottom, y / (size[1] - 1)))
        draw.ellipse([(size[0] - 220, -120), (size[0] + 80, 180)], fill=_lerp_color(top, accent, 0.35))

        y = 150
        if photos[idx]:
            pfp_path = _find_player_pfp(photos[idx])
            if pfp_path:
                try:
                    with Image.open(pfp_path) as img:
                        photo = ImageOps.fit(img.convert("RGB"), (170, 170), Image.Resampling.LANCZOS)
                    circle = Image.new("L", (170, 170), 0)
                    ImageDraw.Draw(circle).ellipse([(0, 0), (169, 169)], fill=255)
                    draw.ellipse([(size[0] // 2 - 91, 39), (size[0] // 2 + 91, 221)], fill=accent)
                    slide.paste(photo, (size[0] // 2 - 85, 45), circle)
                    y = 250
                except Exception:
                    y = 150

        draw.text((size[0] // 2, y), kicker, font=font_kicker, fill=accent, anchor="mm")
        size_h = 72
        font_head = _load_font(size_h, bold=True)
        while draw.textlength(headline, font=font_head) > size[0] - 60 and size_h > 30:
            size_h -= 4
            font_head = _load_font(size_h, bold=True)
        y += 40 + size_h // 2
        draw.text((size[0] // 2, y), headline, font=font_head, fill=(255, 255, 255), anchor="mm")
        y += size_h // 2 + 36
        for line in details:
            for wrapped_line in _wrap_text(line, font_detail, size[0] - 70, draw):
                draw.text((size[0] // 2, y), wrapped_line, font=font_detail, fill=(235, 235, 240), anchor="mm")
                y += 34
        draw.text((size[0] // 2, size[1] - 28), f"{idx + 1} / {len(slides)}", font=_load_font(16, bold=True), fill=accent, anchor="mm")

        for t in (0.35, 0.7):
            frames.append(Image.blend(black, slide, t))
            durations.append(80)
        frames.append(slide)
        durations.append(3500 if idx == len(slides) - 1 else 2300)

    return _gif_bytes(frames, durations, colors=128)


def render_form_chart(player_name: str, history: List[dict]) -> io.BytesIO:
    """Renders a dark-themed PNG bar+trend chart of a player's chronological recent matches."""
    width, height = 780, 400
    bg = (18, 22, 36)
    panel = (26, 32, 50)
    grid_col = (48, 58, 84)
    text_col = (240, 244, 252)
    muted_col = (160, 172, 198)
    goal_col = (56, 189, 248)    # cyan-blue
    assist_col = (250, 204, 21)  # gold
    ga_line_col = (167, 139, 250)  # violet

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    font_title = _load_font(22, bold=True)
    font_sub = _load_font(14, bold=False)
    font_lbl = _load_font(13, bold=True)
    font_val = _load_font(12, bold=True)

    # Outer card panel
    draw.rounded_rectangle([(14, 14), (width - 14, height - 14)], radius=16, fill=panel, outline=grid_col, width=2)

    items = history[-10:]
    draw.text((34, 34), f"RECENT FORM CHART — {player_name.upper()}", font=font_title, fill=text_col, anchor="lm")
    draw.text((34, 60), f"Chronological last {len(items)} match(es) • Oldest → Latest", font=font_sub, fill=muted_col, anchor="lm")

    # Legend (top-right)
    legend = [("Goals", goal_col), ("Assists", assist_col), ("Total G+A", ga_line_col)]
    lx = width - 315
    for label, col in legend:
        draw.rectangle([(lx, 42), (lx + 12, 54)], fill=col)
        draw.text((lx + 18, 48), label, font=font_lbl, fill=text_col, anchor="lm")
        lx += 98

    # Plot box
    left, top, right, bottom = 68, 92, width - 36, height - 66
    max_y = max([max(a["goals"] + a["assists"], 3) for a in items], default=3)

    # Horizontal gridlines
    steps = min(max_y, 6)
    for i in range(steps + 1):
        val = round((max_y * i) / max(steps, 1))
        y = bottom - int(((bottom - top) * i) / max(steps, 1))
        draw.line([(left, y), (right, y)], fill=grid_col, width=1)
        draw.text((left - 10, y), str(val), font=font_val, fill=muted_col, anchor="rm")

    draw.line([(left, top), (left, bottom)], fill=muted_col, width=2)
    draw.line([(left, bottom), (right, bottom)], fill=muted_col, width=2)

    n = max(len(items), 1)
    slot_w = (right - left) / n
    bar_w = max(10, min(26, int(slot_w * 0.28)))

    outcome_colors = {
        "W": (34, 197, 94),
        "L": (239, 68, 68),
        "D": (148, 163, 184),
    }

    line_pts: List[Tuple[int, int]] = []
    for idx, app in enumerate(items):
        cx = int(left + slot_w * (idx + 0.5))
        g = int(app["goals"])
        a = int(app["assists"])
        ga = g + a

        g_h = int((g / max_y) * (bottom - top)) if max_y > 0 else 0
        a_h = int((a / max_y) * (bottom - top)) if max_y > 0 else 0
        ga_y = bottom - (int((ga / max_y) * (bottom - top)) if max_y > 0 else 0)
        line_pts.append((cx, ga_y))

        # Goals bar (left of center)
        if g_h > 0:
            draw.rounded_rectangle(
                [(cx - bar_w - 2, bottom - g_h), (cx - 2, bottom)],
                radius=4,
                fill=goal_col,
            )
            draw.text((cx - bar_w // 2 - 2, bottom - g_h - 10), str(g), font=font_val, fill=goal_col, anchor="mm")

        # Assists bar (right of center)
        if a_h > 0:
            draw.rounded_rectangle(
                [(cx + 2, bottom - a_h), (cx + bar_w + 2, bottom)],
                radius=4,
                fill=assist_col,
            )
            draw.text((cx + bar_w // 2 + 2, bottom - a_h - 10), str(a), font=font_val, fill=assist_col, anchor="mm")

        # Outcome pill badge below X-axis
        out_ch = str(app.get("outcome", "W"))
        pill_col = outcome_colors.get(out_ch, muted_col)
        draw.rounded_rectangle([(cx - 14, bottom + 10), (cx + 14, bottom + 32)], radius=6, fill=pill_col)
        draw.text((cx, bottom + 21), out_ch, font=font_lbl, fill=(15, 23, 42), anchor="mm")
        draw.text((cx, bottom + 43), f"M{idx + 1}", font=font_val, fill=muted_col, anchor="mm")

    if len(line_pts) >= 2:
        draw.line(line_pts, fill=ga_line_col, width=3)
    for pt in line_pts:
        draw.ellipse([(pt[0] - 5, pt[1] - 5), (pt[0] + 5, pt[1] + 5)], fill=ga_line_col, outline=bg, width=2)

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def render_match_summary_card(
    match: MatchRecord,
    home_team: str,
    away_team: str,
    home_score: int,
    away_score: int,
    result: MatchResult,
) -> io.BytesIO:
    """Renders a visual matchday score banner card with scores, result badge, and goalscorers."""
    width, height = 760, 360
    bg = (15, 20, 35)
    card_bg = (22, 28, 48)
    gold = (236, 193, 92)
    cyan = (56, 189, 248)
    text_white = (248, 250, 252)
    text_muted = (160, 172, 198)

    img = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(img)

    # Rounded container
    draw.rounded_rectangle([(14, 14), (width - 14, height - 14)], radius=18, fill=card_bg, outline=(42, 54, 88), width=2)

    # Result Banner at Top
    res_label = "HOME WIN" if result in (MatchResult.HOME_WIN, MatchResult.WIN) else ("AWAY WIN" if result in (MatchResult.AWAY_WIN, MatchResult.LOSS) else "DRAW")
    res_col = (34, 197, 94) if result != MatchResult.DRAW else (234, 179, 8)
    draw.rounded_rectangle([(width // 2 - 70, 22), (width // 2 + 70, 48)], radius=13, fill=(*res_col, 40), outline=res_col, width=2)
    draw.text((width // 2, 35), res_label, font=_load_font(13, bold=True), fill=res_col, anchor="mm")

    # Team Names
    font_team = _load_font(26, bold=True)
    draw.text((width // 4, 90), home_team.upper(), font=font_team, fill=text_white, anchor="mm")
    draw.text((width * 3 // 4, 90), away_team.upper(), font=font_team, fill=text_white, anchor="mm")

    # Center Scoreboard
    draw.rounded_rectangle([(width // 2 - 75, 70), (width // 2 + 75, 140)], radius=12, fill=(12, 16, 28), outline=(50, 64, 102), width=2)
    score_text = f"{home_score} - {away_score}"
    draw.text((width // 2, 105), score_text, font=_load_font(42, bold=True), fill=gold, anchor="mm")

    # Divider line
    draw.line([(35, 158), (width - 35, 158)], fill=(38, 48, 78), width=1)

    # Home and Away Player Performance lists
    if result == MatchResult.DRAW:
        # Nobody won, so sides come from the team name; failing that, home players are recorded first
        named = {n.lower() for n in parse_players_from_team_param(home_team)}
        home_players = [p for p in match.player_stats if p.player.lower() in named]
        if not home_players:
            home_players = match.player_stats[: len(match.player_stats) // 2]
    elif result in (MatchResult.HOME_WIN, MatchResult.WIN):
        home_players = [p for p in match.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
    else:
        home_players = [p for p in match.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]
    away_players = [p for p in match.player_stats if p not in home_players]

    font_stat = _load_font(14, bold=False)
    font_stat_b = _load_font(14, bold=True)

    def _draw_side_players(players: List[PlayerStat], start_x: int, align_right: bool = False):
        y = 180
        for p in players[:4]:
            pfp_path = _find_player_pfp(p.player)
            # Draw player avatar box (Square display, fitted without crop/zoom)
            box_x = start_x - 12 if align_right else start_x + 12
            draw.rounded_rectangle([(box_x - 10, y - 2), (box_x + 10, y + 18)], radius=3, fill=(38, 50, 80), outline=cyan, width=1)
            if pfp_path:
                try:
                    with Image.open(pfp_path) as im:
                        im_rgba = im.convert("RGBA")
                        iw, ih = im_rgba.size
                        scale = min(20 / max(iw, 1), 20 / max(ih, 1))
                        nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
                        resized = im_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
                        px = (box_x - 10) + (20 - nw) // 2
                        py_pos = (y - 2) + (20 - nh) // 2
                        img.paste(resized, (px, py_pos), mask=resized)
                except Exception:
                    pass

            text_x = start_x - 30 if align_right else start_x + 30
            text_anc = "rm" if align_right else "lm"
            stat_txt = f"{p.player} ({p.goals}G, {p.assists}A)"
            draw.text((text_x, y + 8), stat_txt, font=font_stat_b if (p.goals or p.assists) else font_stat, fill=text_white if (p.goals or p.assists) else text_muted, anchor=text_anc)
            y += 32

    _draw_side_players(home_players, width // 4, align_right=False)
    _draw_side_players(away_players, width * 3 // 4, align_right=True)

    # Footer note
    draw.text((width // 2, height - 28), f"ID: {match.match_id} • {match.date}", font=_load_font(12, bold=False), fill=text_muted, anchor="mm")

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def render_tierlist_card(tiers: Dict[str, List[dict]]) -> io.BytesIO:
    """Renders an S/A/B/C tier list graphic of server players."""
    widest_tier = max((len(members) for members in tiers.values()), default=0)
    width, height = max(780, 122 + 88 * widest_tier + 30), 520
    bg = (16, 20, 34)
    panel = (24, 30, 50)

    img = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([(14, 14), (width - 14, height - 14)], radius=18, fill=panel, outline=(42, 54, 88), width=2)
    draw.text((width // 2, 40), "SERVER PLAYER TIER LIST", font=_load_font(22, bold=True), fill=(248, 250, 252), anchor="mm")
    draw.text((width // 2, 64), "Calibrated by Career OVR & Matchday Form", font=_load_font(13, bold=False), fill=(160, 172, 198), anchor="mm")

    tier_configs = [
        ("S", (239, 68, 68), "ELITE / S-TIER (88+ OVR)"),
        ("A", (249, 115, 22), "GOLD RARE (78-87 OVR)"),
        ("B", (59, 130, 246), "SILVER STAR (70-77 OVR)"),
        ("C", (148, 163, 184), "DEVELOPING (<70 OVR)"),
    ]

    start_y = 96
    row_h = 92
    box_w = 68

    for idx, (letter, col, label) in enumerate(tier_configs):
        y = start_y + idx * (row_h + 8)
        # Tier letter block
        draw.rounded_rectangle([(30, y), (30 + box_w, y + row_h)], radius=10, fill=col)
        draw.text((30 + box_w // 2, y + row_h // 2), letter, font=_load_font(32, bold=True), fill=(255, 255, 255), anchor="mm")

        # Tier row background
        draw.rounded_rectangle([(30 + box_w + 10, y), (width - 30, y + row_h)], radius=10, fill=(18, 22, 38), outline=(42, 52, 82), width=1)

        members = tiers.get(letter, [])
        if not members:
            draw.text((30 + box_w + 24, y + row_h // 2), f"No players in this tier ({label})", font=_load_font(14, bold=False), fill=(120, 132, 158), anchor="lm")
            continue

        item_x = 30 + box_w + 24
        for m in members:
            pfp_path = _find_player_pfp(m["player"])
            cx, cy = item_x + 22, y + 34
            draw.rounded_rectangle([(cx - 20, cy - 20), (cx + 20, cy + 20)], radius=6, fill=(34, 44, 70), outline=col, width=2)
            if pfp_path:
                try:
                    with Image.open(pfp_path) as im:
                        im_rgba = im.convert("RGBA")
                        iw, ih = im_rgba.size
                        scale = min(38 / max(iw, 1), 38 / max(ih, 1))
                        nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
                        resized = im_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
                        px = (cx - 19) + (38 - nw) // 2
                        py_pos = (cy - 19) + (38 - nh) // 2
                        img.paste(resized, (px, py_pos), mask=resized)
                except Exception:
                    pass
            # OVR pill badge on top of avatar
            draw.rounded_rectangle([(cx - 16, cy + 12), (cx + 16, cy + 26)], radius=4, fill=(12, 16, 26), outline=col, width=1)
            draw.text((cx, cy + 19), str(m["ovr"]), font=_load_font(10, bold=True), fill=(250, 204, 21), anchor="mm")

            draw.text((cx, y + 74), m["player"], font=_load_font(12, bold=True), fill=(240, 244, 252), anchor="mm")
            item_x += 88

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def render_compare_chart(
    r1: dict,
    rating1: float,
    r2: dict,
    rating2: float,
) -> io.BytesIO:
    """Renders a dark-themed head-to-head comparison bar chart for two players."""
    metrics = [
        ("Goals", float(r1["goals"]), float(r2["goals"]), False),
        ("Assists", float(r1["assists"]), float(r2["assists"]), False),
        ("G/A", float(r1["ga"]), float(r2["ga"]), False),
        ("Wins", float(r1["wins"]), float(r2["wins"]), False),
        ("Win Rate %", float(r1["win_rate"]), float(r2["win_rate"]), True),
        ("GPG", float(r1["gpg"]), float(r2["gpg"]), True),
        ("GAPG", float(r1["gapg"]), float(r2["gapg"]), True),
        ("Card OVR", float(rating1), float(rating2), False),
    ]

    width, height = 780, 470
    bg = (18, 22, 36)
    panel = (26, 32, 50)
    grid_col = (48, 58, 84)
    text_col = (240, 244, 252)
    muted_col = (160, 172, 198)
    p1_col = (59, 130, 246)   # vibrant blue
    p2_col = (245, 158, 11)   # vibrant amber

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    font_title = _load_font(22, bold=True)
    font_hdr = _load_font(16, bold=True)
    font_lbl = _load_font(14, bold=True)
    font_val = _load_font(14, bold=True)

    draw.rounded_rectangle([(14, 14), (width - 14, height - 14)], radius=16, fill=panel, outline=grid_col, width=2)
    p1_name = str(r1["player"])
    p2_name = str(r2["player"])
    draw.text((width // 2, 40), f"{p1_name.upper()}  vs  {p2_name.upper()}", font=font_title, fill=text_col, anchor="mm")

    # Legend centered under title
    draw.rectangle([(width // 2 - 170, 62), (width // 2 - 154, 76)], fill=p1_col)
    draw.text((width // 2 - 146, 69), p1_name, font=font_hdr, fill=p1_col, anchor="lm")
    draw.rectangle([(width // 2 + 30, 62), (width // 2 + 46, 76)], fill=p2_col)
    draw.text((width // 2 + 54, 69), p2_name, font=font_hdr, fill=p2_col, anchor="lm")

    center_x = width // 2
    max_bar_w = 240
    start_y = 108
    row_h = 42

    for idx, (label, v1, v2, is_float) in enumerate(metrics):
        y = start_y + idx * row_h
        max_v = max(v1, v2, 1.0)
        w1 = int((v1 / max_v) * max_bar_w) if v1 > 0 else 4
        w2 = int((v2 / max_v) * max_bar_w) if v2 > 0 else 4

        # Center label pill
        draw.rounded_rectangle([(center_x - 56, y - 13), (center_x + 56, y + 13)], radius=6, fill=(36, 44, 68))
        draw.text((center_x, y), label, font=font_lbl, fill=text_col, anchor="mm")

        # Left bar (Player 1 extends leftwards)
        bar_l_end = center_x - 66
        draw.rounded_rectangle([(bar_l_end - max_bar_w, y - 9), (bar_l_end, y + 9)], radius=5, fill=(34, 41, 62))
        draw.rounded_rectangle([(bar_l_end - w1, y - 9), (bar_l_end, y + 9)], radius=5, fill=p1_col)
        s1 = f"{v1:.1f}" if label in ("Win Rate %", "Rating") else (f"{v1:.2f}" if is_float else f"{int(v1)}")
        draw.text((bar_l_end - max_bar_w - 10, y), s1, font=font_val, fill=p1_col if v1 >= v2 else muted_col, anchor="rm")

        # Right bar (Player 2 extends rightwards)
        bar_r_start = center_x + 66
        draw.rounded_rectangle([(bar_r_start, y - 9), (bar_r_start + max_bar_w, y + 9)], radius=5, fill=(34, 41, 62))
        draw.rounded_rectangle([(bar_r_start, y - 9), (bar_r_start + w2, y + 9)], radius=5, fill=p2_col)
        s2 = f"{v2:.1f}" if label in ("Win Rate %", "Rating") else (f"{v2:.2f}" if is_float else f"{int(v2)}")
        draw.text((bar_r_start + max_bar_w + 10, y), s2, font=font_val, fill=p2_col if v2 >= v1 else muted_col, anchor="lm")

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def render_duo_card(duo: dict) -> io.BytesIO:
    """Renders a dynamic EA FC style dual chemistry card for two teammates."""
    width, height = 860, 480
    bg = (14, 18, 30)
    card_bg = (22, 28, 46)
    accent_gold = (236, 193, 92)
    syn_col = duo.get("synergy_color", (45, 212, 191))
    text_white = (248, 250, 252)
    text_muted = (160, 172, 198)

    img = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(img)

    # Outer border
    draw.rounded_rectangle([(14, 14), (width - 14, height - 14)], radius=20, fill=card_bg, outline=(42, 54, 88), width=3)

    # Header banner
    draw.text((width // 2, 42), "⚡ DYNAMIC DUOS ⚡", font=_load_font(24, bold=True), fill=accent_gold, anchor="mm")
    title_text = f"{duo['title'].upper()} • {duo['synergy_tier']} SYNERGY"
    draw.text((width // 2, 68), title_text, font=_load_font(13, bold=True), fill=syn_col, anchor="mm")

    # Helper to render a player side-card panel
    def _draw_player_panel(card: dict, x_center: int):
        pw, ph = 260, 350
        px0 = x_center - pw // 2
        py0 = 100
        px1 = px0 + pw
        py1 = py0 + ph

        # Sub-panel
        draw.rounded_rectangle([(px0, py0), (px1, py1)], radius=16, fill=(18, 24, 40), outline=accent_gold, width=2)

        # Rating & Position
        draw.text((px0 + 44, py0 + 38), str(card["rating"]), font=_load_font(38, bold=True), fill=text_white, anchor="mm")
        draw.line([(px0 + 24, py0 + 60), (px0 + 64, py0 + 60)], fill=accent_gold, width=2)
        draw.text((px0 + 44, py0 + 78), str(card["position"]), font=_load_font(18, bold=True), fill=accent_gold, anchor="mm")

        # PFP Square
        pfp_cx, pfp_cy = px0 + 170, py0 + 80
        pfp_size = 96
        half_p = pfp_size // 2
        draw.rectangle([(pfp_cx - half_p - 3, pfp_cy - half_p - 3), (pfp_cx + half_p + 3, pfp_cy + half_p + 3)], fill=(28, 36, 60), outline=(*syn_col, 220), width=2)

        pfp_path = _find_player_pfp(str(card["player"]))
        rendered_pfp = False
        if pfp_path:
            try:
                with Image.open(pfp_path) as pfp_img:
                    pfp_rgba = pfp_img.convert("RGBA")
                    w, h = pfp_rgba.size
                    scale = min(pfp_size / max(w, 1), pfp_size / max(h, 1))
                    if w <= pfp_size and h <= pfp_size:
                        scale = 1.0
                    else:
                        scale = min(1.0, scale)
                    nw = max(1, int(round(w * scale)))
                    nh = max(1, int(round(h * scale)))
                    resized = pfp_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
                    draw.rectangle([(pfp_cx - half_p, pfp_cy - half_p), (pfp_cx + half_p, pfp_cy + half_p)], fill=(12, 16, 26))
                    img.paste(resized, (pfp_cx - half_p + (pfp_size - nw) // 2, pfp_cy - half_p + (pfp_size - nh) // 2), mask=resized)
                    rendered_pfp = True
            except Exception:
                rendered_pfp = False

        if not rendered_pfp:
            draw.rectangle([(pfp_cx - half_p, pfp_cy - half_p), (pfp_cx + half_p, pfp_cy + half_p)], fill=(12, 16, 26))
            draw.text((pfp_cx, pfp_cy), str(card["player"])[:2].upper(), font=_load_font(24, bold=True), fill=accent_gold, anchor="mm")

        # Name line
        name_y = py0 + 160
        draw.line([(px0 + 20, name_y), (px1 - 20, name_y)], fill=(42, 54, 88), width=1)
        draw.text((x_center, name_y + 20), str(card["player"]).upper(), font=_load_font(20, bold=True), fill=text_white, anchor="mm")
        draw.line([(px0 + 20, name_y + 40), (px1 - 20, name_y + 40)], fill=(42, 54, 88), width=1)

        # 6 Stats grid
        stats = [
            (card["pace"], "PAC"),
            (card["shooting"], "SHO"),
            (card["passing"], "PAS"),
            (card["dribbling"], "DRI"),
            (card["defending"], "DEF"),
            (card["physical"], "PHY"),
        ]
        s_y = name_y + 60
        for i in range(3):
            v_l, l_l = stats[i]
            draw.text((px0 + 44, s_y + i * 26), str(v_l), font=_load_font(15, bold=True), fill=text_white, anchor="lm")
            draw.text((px0 + 80, s_y + i * 26), l_l, font=_load_font(13, bold=False), fill=text_muted, anchor="lm")
            v_r, l_r = stats[i + 3]
            draw.text((px0 + 145, s_y + i * 26), str(v_r), font=_load_font(15, bold=True), fill=text_white, anchor="lm")
            draw.text((px0 + 182, s_y + i * 26), l_r, font=_load_font(13, bold=False), fill=text_muted, anchor="lm")

    _draw_player_panel(duo["card1"], 175)
    _draw_player_panel(duo["card2"], width - 175)

    cx = width // 2
    draw.line([(290, 260), (cx - 70, 260)], fill=syn_col, width=3)
    draw.line([(cx + 70, 260), (width - 290, 260)], fill=syn_col, width=3)

    draw.rounded_rectangle([(cx - 80, 120), (cx + 80, 420)], radius=16, fill=(16, 22, 38), outline=syn_col, width=2)

    draw.ellipse([(cx - 40, 140), (cx + 40, 220)], fill=(24, 32, 54), outline=accent_gold, width=2)
    draw.text((cx, 172), f"{duo['win_rate']:.0f}%", font=_load_font(22, bold=True), fill=accent_gold, anchor="mm")
    draw.text((cx, 194), "WIN RATE", font=_load_font(9, bold=True), fill=text_muted, anchor="mm")

    cy_list = [240, 275, 310, 345, 380]
    metrics = [
        ("Matches", f"{duo['matches_together']}"),
        ("Wins", f"{duo['wins_together']}"),
        ("Combined G/A", f"{duo['combined_ga']}"),
        ("Clean Sheets", f"{duo['clean_sheets_together']}"),
        ("Avg OVR", f"{duo['avg_ovr']}"),
    ]
    for y_pos, (lbl, val) in zip(cy_list, metrics):
        draw.text((cx - 65, y_pos), lbl, font=_load_font(11, bold=False), fill=text_muted, anchor="lm")
        draw.text((cx + 65, y_pos), val, font=_load_font(13, bold=True), fill=text_white, anchor="rm")
        draw.line([(cx - 65, y_pos + 14), (cx + 65, y_pos + 14)], fill=(36, 46, 72), width=1)

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def render_squad_pitch(lineup: dict, title: str = "SERVER STARTING LINEUP") -> io.BytesIO:
    """Renders a tactical pitch visualizer showing starting lineup positioning and player badges."""
    width, height = 820, 620
    img = Image.new("RGBA", (width, height), (15, 20, 32))
    draw = ImageDraw.Draw(img)

    px0, py0 = 30, 80
    px1, py1 = width - 30, height - 25
    pw = px1 - px0
    ph = py1 - py0

    stripe_h = 36
    num_stripes = (ph // stripe_h) + 1
    for i in range(num_stripes):
        sy0 = py0 + i * stripe_h
        sy1 = min(py1, sy0 + stripe_h)
        col = (24, 76, 42) if (i % 2 == 0) else (20, 66, 36)
        draw.rectangle([(px0, sy0), (px1, sy1)], fill=col)

    white_line = (255, 255, 255, 175)
    draw.rectangle([(px0, py0), (px1, py1)], outline=white_line, width=2)

    mid_y = (py0 + py1) // 2
    draw.line([(px0, mid_y), (px1, mid_y)], fill=white_line, width=2)

    cx = (px0 + px1) // 2
    draw.ellipse([(cx - 55, mid_y - 55), (cx + 55, mid_y + 55)], outline=white_line, width=2)
    draw.ellipse([(cx - 4, mid_y - 4), (cx + 4, mid_y + 4)], fill=white_line)

    draw.rectangle([(cx - 100, py0), (cx + 100, py0 + 65)], outline=white_line, width=2)
    draw.rectangle([(cx - 50, py0), (cx + 50, py0 + 25)], outline=white_line, width=2)

    draw.rectangle([(cx - 100, py1 - 65), (cx + 100, py1)], outline=white_line, width=2)
    draw.rectangle([(cx - 50, py1 - 25), (cx + 50, py1)], outline=white_line, width=2)

    draw.rounded_rectangle([(px0, 14), (px1, 68)], radius=12, fill=(18, 24, 40), outline=(42, 56, 88), width=2)
    draw.text((width // 2, 33), title.upper(), font=_load_font(20, bold=True), fill=(236, 193, 92), anchor="mm")
    sub_title = f"Squad Average: {lineup.get('avg_ovr', 75)} OVR • {lineup.get('squad_size', 0)} Active Teammates"
    draw.text((width // 2, 54), sub_title, font=_load_font(12, bold=False), fill=(160, 172, 198), anchor="mm")

    def _draw_player_node(player_card: dict, node_x: int, node_y: int):
        box_s = 48
        half_s = box_s // 2

        draw.rectangle(
            [(node_x - half_s - 2, node_y - half_s - 2), (node_x + half_s + 2, node_y + half_s + 2)],
            fill=(18, 24, 40),
            outline=(236, 193, 92),
            width=2,
        )

        pfp_path = _find_player_pfp(str(player_card["player"]))
        rendered = False
        if pfp_path:
            try:
                with Image.open(pfp_path) as p_img:
                    p_rgba = p_img.convert("RGBA")
                    w, h = p_rgba.size
                    scale = min(box_s / max(w, 1), box_s / max(h, 1))
                    nw = max(1, int(round(w * scale)))
                    nh = max(1, int(round(h * scale)))
                    resized = p_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
                    draw.rectangle([(node_x - half_s, node_y - half_s), (node_x + half_s, node_y + half_s)], fill=(10, 14, 24))
                    img.paste(resized, (node_x - half_s + (box_s - nw) // 2, node_y - half_s + (box_s - nh) // 2), mask=resized)
                    rendered = True
            except Exception:
                rendered = False

        if not rendered:
            draw.rectangle([(node_x - half_s, node_y - half_s), (node_x + half_s, node_y + half_s)], fill=(14, 20, 34))
            draw.text((node_x, node_y), str(player_card["player"])[:2].upper(), font=_load_font(18, bold=True), fill=(236, 193, 92), anchor="mm")

        draw.rounded_rectangle([(node_x - half_s - 14, node_y - half_s - 8), (node_x - half_s + 8, node_y - half_s + 10)], radius=4, fill=(15, 23, 42), outline=(56, 189, 248), width=1)
        draw.text((node_x - half_s - 3, node_y - half_s + 1), str(player_card["position"]), font=_load_font(9, bold=True), fill=(56, 189, 248), anchor="mm")

        draw.rounded_rectangle([(node_x + half_s - 8, node_y - half_s - 8), (node_x + half_s + 14, node_y - half_s + 10)], radius=4, fill=(15, 23, 42), outline=(236, 193, 92), width=1)
        draw.text((node_x + half_s + 3, node_y - half_s + 1), str(player_card["rating"]), font=_load_font(10, bold=True), fill=(250, 204, 21), anchor="mm")

        p_name = str(player_card["player"])
        nw_pill = max(60, len(p_name) * 8 + 14)
        draw.rounded_rectangle([(node_x - nw_pill // 2, node_y + half_s + 4), (node_x + nw_pill // 2, node_y + half_s + 20)], radius=5, fill=(10, 14, 24), outline=(42, 54, 88), width=1)
        draw.text((node_x, node_y + half_s + 12), p_name, font=_load_font(11, bold=True), fill=(248, 250, 252), anchor="mm")

    goalkeepers = lineup.get("goalkeepers", [])
    raw_attackers = lineup.get("attackers", [])
    raw_midfielders = lineup.get("midfielders", [])
    raw_defenders = lineup.get("defenders", [])

    # Strict tactical positioning left-to-right
    # Defenders: LB on far left, CBs in the middle, RB on far right
    lb = [p for p in raw_defenders if p.get("position") == "LB"]
    cb = [p for p in raw_defenders if p.get("position") == "CB"]
    rb = [p for p in raw_defenders if p.get("position") == "RB"]
    others_d = [p for p in raw_defenders if p.get("position") not in ("LB", "CB", "RB")]
    defenders = lb + sorted(cb + others_d, key=lambda p: (p.get("rating", 0), p.get("defending", 0)), reverse=True) + rb

    # Attackers: LW on far left, STs in the middle, RW on far right
    lw = [p for p in raw_attackers if p.get("position") == "LW"]
    st = [p for p in raw_attackers if p.get("position") in ("ST", "CF")]
    rw = [p for p in raw_attackers if p.get("position") == "RW"]
    others_a = [p for p in raw_attackers if p.get("position") not in ("LW", "ST", "CF", "RW")]
    attackers = lw + sorted(st + others_a, key=lambda p: (p.get("rating", 0), p.get("shooting", 0)), reverse=True) + rw

    # Midfielders: LCM on the left, CAM/CDM in the center, RCM on the right
    cam = [p for p in raw_midfielders if p.get("position") == "CAM"]
    cdm = [p for p in raw_midfielders if p.get("position") == "CDM"]
    cm = [p for p in raw_midfielders if p.get("position") == "CM"]
    others_m = [p for p in raw_midfielders if p.get("position") not in ("CAM", "CDM", "CM")]
    all_cm = cm + others_m
    if cam and len(all_cm) >= 2:
        midfielders = [all_cm[0]] + cam + all_cm[1:]
    elif cam:
        midfielders = cam + all_cm
    elif cdm and len(all_cm) >= 2:
        midfielders = [all_cm[0]] + cdm + all_cm[1:]
    else:
        midfielders = sorted(raw_midfielders, key=lambda p: p.get("rating", 0), reverse=True)

    def _distribute_row(players: List[dict], y_row: int):
        count = len(players)
        if count == 0:
            return
        step = pw // (count + 1)
        for idx, p in enumerate(players, start=1):
            _draw_player_node(p, px0 + idx * step, y_row)

    if goalkeepers:
        _distribute_row(attackers, py0 + int(ph * 0.16))
        _distribute_row(midfielders, py0 + int(ph * 0.42))
        _distribute_row(defenders, py0 + int(ph * 0.68))
        _distribute_row(goalkeepers, py0 + int(ph * 0.90))
    else:
        _distribute_row(attackers, py0 + int(ph * 0.22))
        _distribute_row(midfielders, py0 + int(ph * 0.52))
        _distribute_row(defenders, py0 + int(ph * 0.80))

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def _png_bytes(img: Image.Image) -> io.BytesIO:
    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out


def _fit_text(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: int, bold: bool = True):
    """The largest font up to `size` at which the text fits the width."""
    font = _load_font(size, bold=bold)
    while draw.textlength(text, font=font) > max_width and size > 9:
        size -= 1
        font = _load_font(size, bold=bold)
    return font


def render_matchup_grid(grid: dict) -> io.BytesIO:
    """Table of every player's record against every opponent: rows are 'me', columns 'them'."""
    players, cells = grid["players"], grid["cells"]
    cell_w, cell_h, label_w, top_h = 86, 58, 140, 130
    width = label_w + cell_w * len(players) + 20
    width = max(width, 620)
    height = top_h + cell_h * len(players) + 20
    img = Image.new("RGB", (width, height), (18, 22, 36))
    draw = ImageDraw.Draw(img)
    white, muted, panel = (240, 244, 252), (150, 162, 190), (30, 37, 58)

    draw.text((20, 18), "WHO BEATS WHO", font=_load_font(30, bold=True), fill=white)
    draw.text(
        (20, 58),
        "Read across: the row player's wins-losses against the column player (+D = draws)",
        font=_fit_text(draw, "Read across: the row player's wins-losses against the column player (+D = draws)", 16, width - 40, False),
        fill=muted,
    )

    for i, name in enumerate(players):
        x = label_w + i * cell_w + cell_w // 2
        draw.text((x, top_h - 20), name, font=_fit_text(draw, name, 16, cell_w - 8), fill=white, anchor="mm")
        y = top_h + i * cell_h + cell_h // 2
        draw.text((label_w - 12, y), name, font=_fit_text(draw, name, 18, label_w - 24), fill=white, anchor="rm")

    for row, me in enumerate(players):
        for col, opp in enumerate(players):
            x0, y0 = label_w + col * cell_w, top_h + row * cell_h
            box = [(x0 + 2, y0 + 2), (x0 + cell_w - 3, y0 + cell_h - 3)]
            record = cells.get((me, opp))
            if me == opp:
                draw.rounded_rectangle(box, radius=8, fill=(12, 15, 25))
                continue
            if not record:
                draw.rounded_rectangle(box, radius=8, fill=panel)
                draw.text((x0 + cell_w // 2, y0 + cell_h // 2), "-", font=_load_font(16), fill=(80, 90, 116), anchor="mm")
                continue
            wins, draws, losses = record
            decided = wins + losses
            share = wins / decided if decided else 0.5
            edge = (34, 160, 90) if share >= 0.5 else (200, 62, 70)
            # Fewer matches, fainter colour: one lucky win shouldn't look like dominance
            strength = abs(share - 0.5) * 2 * min(1.0, (decided + 1) / 6)
            draw.rounded_rectangle(box, radius=8, fill=_lerp_color((58, 66, 92), edge, strength))
            y_mid = y0 + cell_h // 2 - (7 if draws else 0)
            draw.text((x0 + cell_w // 2, y_mid), f"{wins}-{losses}", font=_load_font(20, bold=True), fill=white, anchor="mm")
            if draws:
                draw.text((x0 + cell_w // 2, y_mid + 18), f"+{draws}D", font=_load_font(12), fill=(225, 228, 238), anchor="mm")
    return _png_bytes(img)


RACE_GOAL_COLOR = (56, 189, 248)
RACE_ASSIST_COLOR = (250, 204, 21)
RACE_ROWS = 8


def render_race_gif(race: dict, stat: str = "both") -> io.BytesIO:
    """Animated bar race of a month's goals, assists or both, one match day at a time."""
    size = (720, 560)
    top, row_h, bar_x, bar_max = 112, 52, 190, 460
    days = race["days"]

    def _parts(totals: Tuple[int, int]) -> Tuple[int, int]:
        goals, assists = totals
        return (goals if stat != "assists" else 0, assists if stat != "goals" else 0)

    # Each step's standings: who sits in which row, and how long their bar is
    steps: List[Dict[str, Tuple[float, float, float]]] = []
    for day in days:
        parts = {p: _parts(t) for p, t in day["totals"].items()}
        order = sorted((p for p in parts if sum(parts[p]) > 0), key=lambda p: (-sum(parts[p]), -parts[p][0], p.lower()))
        steps.append({p: (float(i), float(parts[p][0]), float(parts[p][1])) for i, p in enumerate(order)})

    peak = max((g + a for step in steps for _, g, a in step.values()), default=1) or 1
    what = {"goals": "GOALS", "assists": "ASSISTS"}.get(stat, "GOALS + ASSISTS")
    title = f"{race['season_label'].upper()} RACE: {what}"

    photos: Dict[str, Optional[Image.Image]] = {}
    circle = Image.new("L", (38, 38), 0)
    ImageDraw.Draw(circle).ellipse([(0, 0), (37, 37)], fill=255)

    def _photo(name: str) -> Optional[Image.Image]:
        if name not in photos:
            photos[name] = None
            path = _find_player_pfp(name)
            if path:
                try:
                    with Image.open(path) as raw:
                        photos[name] = ImageOps.fit(raw.convert("RGB"), (38, 38), Image.Resampling.LANCZOS)
                except Exception:
                    pass
        return photos[name]

    def _frame(rows: Dict[str, Tuple[float, float, float]], date: datetime) -> Image.Image:
        img = Image.new("RGB", size, (18, 22, 36))
        draw = ImageDraw.Draw(img)
        draw.text((24, 22), title, font=_fit_text(draw, title, 28, 520), fill=(240, 244, 252))
        draw.text((size[0] - 24, 26), f"{date:%d %b}", font=_load_font(28, bold=True), fill=(167, 139, 250), anchor="ra")
        if stat == "both":
            for x, color, label in ((24, RACE_GOAL_COLOR, "Goals"), (110, RACE_ASSIST_COLOR, "Assists")):
                draw.rectangle([(x, 70), (x + 14, 84)], fill=color)
                draw.text((x + 22, 77), label, font=_load_font(15), fill=(160, 172, 198), anchor="lm")

        for name, (rank, goals, assists) in sorted(rows.items(), key=lambda kv: -kv[1][0]):
            if rank > RACE_ROWS - 0.5:
                continue
            y = int(top + rank * row_h)
            draw.text((bar_x - 56, y + 19), name, font=_fit_text(draw, name, 19, bar_x - 68), fill=(240, 244, 252), anchor="rm")
            photo = _photo(name)
            if photo:
                img.paste(photo, (bar_x - 48, y), circle)
            goal_end = bar_x + int(bar_max * goals / peak)
            assist_end = goal_end + int(bar_max * assists / peak)
            if goal_end > bar_x:
                draw.rectangle([(bar_x, y + 4), (goal_end, y + 34)], fill=RACE_GOAL_COLOR)
            if assist_end > goal_end:
                draw.rectangle([(goal_end, y + 4), (assist_end, y + 34)], fill=RACE_ASSIST_COLOR)
            draw.text((assist_end + 10, y + 19), str(round(goals + assists)), font=_load_font(20, bold=True), fill=(240, 244, 252), anchor="lm")
        return img

    frames: List[Image.Image] = [_frame(steps[0], days[0]["date"])]
    durations: List[int] = [700]
    tweens = 4
    for i in range(1, len(steps)):
        before, after = steps[i - 1], steps[i]
        for t in range(1, tweens + 1):
            f = t / tweens
            rows = {}
            for name, (rank, goals, assists) in after.items():
                # Players new to the table slide up from below it
                old_rank, old_goals, old_assists = before.get(name, (float(RACE_ROWS), 0.0, 0.0))
                rows[name] = (
                    old_rank + (rank - old_rank) * f,
                    old_goals + (goals - old_goals) * f,
                    old_assists + (assists - old_assists) * f,
                )
            frames.append(_frame(rows, days[i]["date"]))
            durations.append(420 if t == tweens else 80)
    durations[-1] = 6000
    return _gif_bytes(frames, durations, colors=96)
