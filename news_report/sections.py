"""Public semiconductor section listings. Article dates are verified again after download."""
from datetime import date
import re
from urllib.parse import urljoin, urlsplit

from lxml import etree, html

from .models import Article


SECTIONS = {
    '디일렉 반도체': 'https://www.thelec.kr/news/articleList.html?sc_section_code=S1N2&view_type=sm',
    '테크월드 반도체': 'https://www.epnc.co.kr/news/articleList.html?sc_section_code=S1N31&view_type=sm',
    '디지털데일리 반도체': 'https://www.ddaily.co.kr/semiconductor',
    '전자신문 반도체': 'https://www.etnews.com/news/section.html?id1=10',
    '지디넷 반도체': 'https://zdnet.co.kr/news/?lstcode=0050',
}


def listing_rows(root, source, end):
    if source in ('디일렉 반도체', '테크월드 반도체'):
        for row in root.xpath('//li[contains(@class,"altlist-webzine-item")]'):
            stamp = row.xpath('string(.//div[@class="altlist-info-item"][last()])').strip()
            if re.match(r'^\d\d-\d\d ', stamp):
                year = end.year - int(stamp[:5] > end.strftime('%m-%d') and end.month == 1)
                stamp = f'{year}-{stamp}'
            for link in row.xpath('.//h2/a[@href]'):
                yield link, link.text_content(), stamp, row.xpath('string(.//p)')
    elif source == '지디넷 반도체':
        for link in root.xpath('//a[starts-with(@href,"/view/?no=")][.//h3]'):
            stamp = link.get('href').split('=', 1)[1][:8]
            yield link, link.xpath('string(.//h3)'), stamp, link.xpath('string(.//p)')
    elif source == '디지털데일리 반도체':
        for row in root.xpath('//li[.//div[@class="byline"]]'):
            stamp = row.xpath('string(.//div[@class="byline"])').split('|')[-1].strip()
            for link in row.xpath('.//p[@class="title"]/a[@href]'):
                yield link, link.text_content(), stamp, row.xpath('string(.//p[@class="body"])')
    elif source == '전자신문 반도체':
        for row in root.xpath('//div[@class="text"][.//span[@class="date"]]'):
            for link in row.xpath('.//strong/a[@href]'):
                yield link, link.text_content(), row.xpath('string(.//span[@class="date"])'), row.xpath('string(.//p)')


def read_section(source, start, end, fetch, cancel_check):
    url = SECTIONS[source]
    articles = {}
    for page in range(1, 4):
        cancel_check()
        page_url = url + ('&' if '?' in url else '?') + f'page={page}'
        if page == 1 and source != '지디넷 반도체':
            page_url = url
        try:
            raw = fetch(page_url)
            root = html.fromstring(raw.decode('utf-8', errors='replace'))
        except (OSError, ValueError, etree.Error):
            if articles:
                break
            raise
        dates = []
        before = len(articles)
        for link, title, stamp, summary in listing_rows(root, source, end):
            try:
                day = date.fromisoformat(stamp.strip()[:10])
            except ValueError:
                continue
            dates.append(day)
            target = urljoin(url, link.get('href'))
            if not start <= day <= end or urlsplit(target).hostname != urlsplit(url).hostname:
                continue
            title = ' '.join(title.split())
            if title:
                articles[target] = Article(title, target, '', day.isoformat(),
                                           body=' '.join(summary.split())[:400], source=source)
        if not dates and page == 1:
            raise ValueError('기사 목록에서 발행일을 읽을 수 없습니다.')
        if before == len(articles) or min(dates) < start:
            break
    return list(articles.values())
