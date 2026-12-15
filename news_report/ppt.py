"""Compose an editable 16:9 briefing using only text, links and simple geometry."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import os
import tempfile
from urllib.parse import urlsplit

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.util import Inches, Pt

from .byline import byline
from .models import CATEGORIES, Job

NAVY, BLUE, MINT = '12273E', '2058BA', '36D9B2'
INK, LIGHT, GRAY, WHITE = '193047', 'F0F5FC', '516680', 'FFFFFF'
W = 40 / 3


def block(slide, x, y, w, h, color):
    rect = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *map(Inches, (x, y, w, h)))
    rect.fill.solid()
    rect.fill.fore_color.rgb = RGBColor.from_string(color)
    rect.line.fill.background()
    rect.shadow.inherit = False


def label(slide, name, text, box, size, color=INK, bold=False, *, heading=''):
    item = slide.shapes.add_textbox(*map(Inches, box))
    item.name = name
    frame = item.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = frame.paragraphs[0]
    p.space_before = p.space_after = Pt(0)
    body = ' '.join(text.split())
    parts = [(heading, True), (': ' + body, bold)] if heading else [(body, bold)]
    for content, emphasized in parts:
        run = p.add_run()
        run.text = content
        run.font.name = 'Malgun Gothic'
        run.font.size = Pt(size)
        run.font.bold = emphasized
        run.font.color.rgb = RGBColor.from_string(color)
    return run


def build_report(job: Job, destination: Path) -> list[str]:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(W), Inches(7.5)
    deck.core_properties.author = 'ChipBrief'
    deck.core_properties.title = f'반도체 뉴스 브리핑 · {job.run_date}'
    deck.core_properties.comments = ''
    blank = deck.slide_layouts[6]
    items = [(i, a) for i, a in enumerate(job.slots, 1) if a]
    counts = Counter(a.category for _, a in items)
    cover = deck.slides.add_slide(blank)
    block(cover, 0, 0, W, 7.5, NAVY)
    block(cover, .75, 1.5, .9, .08, MINT)
    label(cover, 'brand', 'ChipBrief   /   SEMICONDUCTOR', (.75, .65, 9, .5), 16, MINT, True)
    label(cover, 'title', '반도체 뉴스 브리핑', (.75, 2, 12, 1.15), 51, WHITE, True)
    label(cover, 'date', job.run_date, (.8, 3.25, 8, .6), 25, WHITE)
    for n, category in enumerate(CATEGORIES):
        x = .8 + 4 * n
        block(cover, x, 5.15, 3.6, .015, '49627B')
        label(cover, category, f'{category}   {counts[category]}건', (x, 5.52, 3.6, .65), 21, WHITE)
    contents = deck.slides.add_slide(blank)
    label(contents, 'title', '기사 한눈에 보기', (.65, .3, 9, .7), 26, NAVY, True)
    for n, (i, a) in enumerate(items):
        y = 1.28 + n * .72
        block(contents, .65, y, 12, .012, 'D5E2EF')
        label(contents, 'index', f'{i:02}', (.65, y, .6, .66), 14, BLUE)
        label(contents, 'category', a.category, (1.27, y, 1.7, .66), 13, GRAY)
        label(contents, 'headline', a.title, (3, y, 9.6, .66), 14)

    warnings = []
    for i, a in enumerate(job.slots, 1):
        slide = deck.slides.add_slide(blank)
        if a is None:
            continue
        block(slide, 0, 0, W, .65, NAVY)
        label(slide, 'section', f'{i:02}   /   {a.category}', (.6, 0, 5, .65), 14, MINT)
        label(slide, 'date', job.run_date, (10.9, 0, 2, .65), 13, WHITE)
        label(slide, 'headline', a.title, (.6, .82, 12.1, 1.02), 24, NAVY, True)
        block(slide, .6, 2, 12.1, .82, LIGHT)
        label(slide, 'point', a.key_point, (.86, 2, 11.65, .82), 17, BLUE, heading='핵심 포인트')
        for x, width, key, heading in ((.6, 6.9, 'summary', '요약'), (8.05, 4.65, 'implication', '시사점')):
            border = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *map(Inches, (x-.12, 2.98, width+.24, 3.48)))
            border.name = key + '-border'
            border.fill.background()
            border.shadow.inherit = False
            border.line.color.rgb = RGBColor.from_string('CBDCEC')
            border.line.width = Pt(1)
            label(slide, key + '-label', heading, (x, 3, width, .48), 15, BLUE, True)
            label(slide, key, getattr(a, key), (x, 3.52, width, 2.86), 13)
        block(slide, .6, 6.65, 12.1, .015, 'D5E2EF')
        label(slide, 'byline', ', '.join(filter(None, byline(a))), (.6, 6.72, 5.7, .5), 12, GRAY)
        link = label(slide, 'link', f'{a.published}   원문 보기', (6.35, 6.72, 3.7, .5), 12, BLUE)
        if a.url.startswith('https://example.org/demo/'):
            link.text = '시연용 가상 기사'
        elif urlsplit(a.url).scheme in ('https', 'http'):
            link.hyperlink.address = a.url
        if a.review_required or a.mode == 'extract':
            label(slide, 'flag', '검토 필요', (11.35, 6.72, 1.3, .5), 12, 'A74612')
            warnings.append(f'{i}번째 기사 검토 필요 · {a.title}')

    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=destination.parent, suffix='.pptx')
    os.close(fd)
    try:
        deck.save(name)
        if len(Presentation(name).slides) != len(job.slots) + 2:
            raise ValueError('저장한 슬라이드 수를 확인하세요.')
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)
    return warnings
