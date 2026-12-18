#!/usr/bin/env python3
"""Atualiza notícias públicas via Google News RSS, sem bibliotecas externas."""
import datetime as dt
import email.utils
import json
import pathlib
import re
import time
import urllib.error
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT=pathlib.Path(__file__).resolve().parent
DEST=ROOT/'noticias.json'
QUERY_TERMS = [
    'site:adesg.org.br',
    '"ADESG Nacional" OR "Associação dos Diplomados da Escola Superior de Guerra"',
    '"Escola Superior de Guerra" Brasil',
    '"Escola Superior de Defesa" Brasil',
    'site:gov.br/defesa "Ministério da Defesa"',
    'site:eb.mil.br "Exército Brasileiro"',
    'site:marinha.mil.br "Marinha do Brasil"',
    'site:fab.mil.br "Força Aérea Brasileira"',
    '"Curso de Estudos de Política e Estratégia" OR "curso de defesa nacional"',
    '"planejamento estratégico" ("Forças Armadas" OR "defesa nacional")',
    '"estratégia nacional de defesa" OR "política nacional de defesa"',
    'geopolítica (Brasil OR "América do Sul" OR "Atlântico Sul")',
    '"soberania nacional" (Brasil OR Amazônia OR fronteiras)',
    '"inteligência artificial" ("defesa nacional" OR "Forças Armadas" OR "tecnologia militar")',
    '"tecnologia de defesa" OR "base industrial de defesa" OR "indústria de defesa"',
    '"defesa cibernética" OR "soberania digital" Brasil',
    '"segurança internacional" (Brasil OR "América do Sul" OR "Atlântico Sul")',
    '"vigilância de fronteiras" Brasil OR "segurança marítima" Brasil',
]
# Agrupa temas: seis consultas em vez de dezoito por execução.
QUERIES = [' OR '.join(f'({term})' for term in QUERY_TERMS[i:i+3])
           for i in range(0, len(QUERY_TERMS), 3)]
FALLBACK_FEEDS = [
    ('Agência Brasil', 'https://agenciabrasil.ebc.com.br/rss/politica/feed.xml'),
    ('Agência Brasil', 'https://agenciabrasil.ebc.com.br/rss/internacional/feed.xml'),
    ('Governo do Brasil', 'https://gov.br/pt-br/noticias/justica-e-seguranca/RSS'),
]
OFF_TOPIC = re.compile(r'\bdefesa\W+civil\b|\balertas?\s+meteorologicos?\b|\badesg\W+(?:mt|mato grosso)\b|\bdelegacia(?:\s+regional)?\s+(?:de\s+)?mato grosso\b|adesgmt\.org\.br')


TOPICS = re.compile(
    r'\b(?:adesg|esg|escola superior de (?:guerra|defesa)|'
    r'associacao dos diplomados da escola superior de guerra|'
    r'curso de estudos de politica e estrategia|ministerio da defesa|'
    r'forcas? armadas?|exercito|marinha|aeronautica|forca aerea|'
    r'geopolitic[ao]s?|defesa nacional|(?:estrategia|politica) nacional de defesa|estrategia militar|'
    r'planejamento estrategico|tecnologias? de defesa|tecnologia militar|'
    r'industria de defesa|base industrial de defesa|defesa cibernetica|'
    r'soberania digital|seguranca internacional|seguranca maritima|'
    r'vigilancia de fronteiras|exercicio militar|treinamento de guerra|'
    r'robos terrestres|operacao militar)\b'
)
SOVEREIGNTY = re.compile(r'\bsoberania\b')
STRATEGIC_CONTEXT = re.compile(r'\b(?:defesa|fronteiras?|amazonia|atlantico sul|territorial|militar)\b')
SOCIAL_SOURCES = {'instagram', 'facebook', 'tiktok', 'x', 'twitter', 'threads', 'youtube'}
OFFICIAL_DOMAINS = {'adesg.org.br', 'eb.mil.br', 'marinha.mil.br', 'fab.mil.br'}
STOP_WORDS = {'para', 'sobre', 'entre', 'apos', 'como', 'mais', 'pelo', 'pela', 'pelos', 'pelas', 'este', 'esta'}


def normalize(text):
    return ''.join(char for char in unicodedata.normalize('NFD', text.casefold())
                   if not unicodedata.combining(char))


def headline(item):
    suffix = ' - ' + item['source']
    title = item['title']
    return normalize(title.removesuffix(suffix))


def is_relevant(item):
    title = headline(item)
    source = normalize(item['source'])
    source_url = urllib.parse.urlsplit(item.get('source_url', ''))
    host = source_url.hostname or ''
    if OFF_TOPIC.search(f"{title} {source} {host}") or source in SOCIAL_SOURCES:
        return False
    if re.search(r'\b(?:enem|gabarito)\b', title):
        return False
    official = any(host == domain or host.endswith('.' + domain) for domain in OFFICIAL_DOMAINS)
    official_defense = host in {'gov.br', 'www.gov.br'} and source_url.path.startswith('/defesa')
    sovereignty = SOVEREIGNTY.search(title) and STRATEGIC_CONTEXT.search(title)
    return bool(official or official_defense or TOPICS.search(title) or sovereignty)


def select_news(items, limit=24, *, trusted_previous=False):
    selected = []
    seen = []
    for item in sorted(items, key=lambda item: item['date'], reverse=True):
        if not (trusted_previous and item.get('_previous')) and not is_relevant(item):
            continue
        title = headline(item)
        words = set(re.findall(r'\b\w{4,}\b', title)) - STOP_WORDS
        if any(title == previous or
               (len(words & previous_words) >= 4 and
                len(words & previous_words) / len(words | previous_words) >= 0.65)
               for previous, previous_words in seen):
            continue
        seen.append((title, words))
        selected.append({key: value for key, value in item.items() if key not in {'source_url', '_previous'}})
        if len(selected) == limit:
            break
    return selected

HEADERS = {'User-Agent': 'ADESGMT-NewsBot/1.1 (RSS reader)'}

def get_xml(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=18) as response:
        return ET.fromstring(response.read(5_000_001))


def parse_feed(root, default_source='Notícias', default_url=''):
    # RSS 2.0, RDF e Atom: compara os nomes locais dos elementos.
    def local(tag):
        return tag.rsplit('}', 1)[-1]

    def child(entry, *names):
        return next((el for el in entry if local(el.tag) in names), None)

    def value(entry, *names):
        el = child(entry, *names)
        return (el.text or '').strip() if el is not None else ''

    for entry in root.iter():
        if local(entry.tag) not in {'item', 'entry'}:
            continue
        title = value(entry, 'title')
        links = [el for el in entry if local(el.tag) == 'link']
        link = next(((el.get('href') or el.text or '').strip()
                     for el in links if el.get('rel', 'alternate') == 'alternate'), '')
        if not title or not link.startswith('https://'):
            continue
        source_el = child(entry, 'source')
        source = ((source_el.text or '').strip() if source_el is not None else '') or default_source
        source_url = (source_el.get('url', '') if source_el is not None else '') or default_url
        date_str = value(entry, 'pubDate', 'date', 'published', 'updated')
        try:
            date = email.utils.parsedate_to_datetime(date_str).date().isoformat()
        except (TypeError, ValueError, IndexError, OverflowError):
            try:
                date = dt.date.fromisoformat(date_str[:10]).isoformat()
            except ValueError:
                continue
        yield {'title': title, 'url': link, 'source': source, 'date': date,
               'source_url': source_url}


def fetch(query):
    url = 'https://news.google.com/rss/search?' + urllib.parse.urlencode({
        'q': f'({query}) -"Defesa Civil" -site:adesgmt.org.br',
        'hl': 'pt-BR', 'gl': 'BR', 'ceid': 'BR:pt-419'})
    return list(parse_feed(get_xml(url)))


def fetch_fallback(source, url):
    return list(parse_feed(get_xml(url), source, url))


def load_previous():
    try:
        payload = json.loads(DEST.read_text(encoding='utf-8'))
        items = payload['items']
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict)
                and all(isinstance(item.get(k), str) for k in ('title', 'url', 'source', 'date'))
                and item['url'].startswith('https://')]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def main():
    candidates, errors = [], []
    consecutive_errors = 0
    for index, query in enumerate(QUERIES):
        if index:
            time.sleep(3)
        try:
            candidates.extend(fetch(query))
            consecutive_errors = 0
        except (OSError, ET.ParseError) as exc:
            errors.append(f'Google News consulta {index + 1}: {exc}')
            consecutive_errors += 1
            # 429: interrompe imediatamente, respeitando o limite do provedor.
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                break
            # 503/timeout: não insiste indefinidamente em um serviço indisponível.
            if consecutive_errors >= 2:
                break
            time.sleep(8)

    if errors or len(select_news(candidates)) < 24:
        for source, url in FALLBACK_FEEDS:
            try:
                candidates.extend(fetch_fallback(source, url))
            except (OSError, ET.ParseError) as exc:
                errors.append(f'{source} ({url}): {exc}')

    for error in errors:
        print(error)
    fresh = select_news(candidates)
    previous = load_previous()
    if not fresh:
        if previous:
            print('::warning::Nenhuma notícia nova relevante recebida; arquivo anterior preservado.')
            return
        raise SystemExit('Nenhuma notícia recebida e não existe acervo anterior válido.')

    # Mescla com o acervo: fontes parciais não fazem desaparecer notícias recentes.
    items = select_news(candidates + [dict(item, _previous=True) for item in previous],
                        trusted_previous=True)
    if items == previous:
        print('Nenhuma alteração no acervo; arquivo anterior preservado.')
        return

    payload = {'updated': dt.datetime.now(dt.timezone.utc).isoformat(), 'items': items}
    temp = DEST.with_suffix('.json.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(DEST)
    print(f'{len(items)} notícias salvas. Buscas indisponíveis: {len(errors)}')


if __name__ == '__main__':
    main()
