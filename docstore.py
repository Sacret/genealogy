#!/usr/bin/env python3
"""Хранилище документов и журнал поисков.

Каждый документ живёт в папке по своему идентификатору из URL, а папки
разложены по префиксу и сотне номеров:

    vol/bv/00004/bv0000407/
        meta.json       заголовок, URL, число страниц, dpi
        scans/          pNNNN.jpg
        ocr/            pNNNN.txt
        searches.jsonl  журнал: что искали, когда, с каким результатом
"""

import html as html_lib
import json
import os
import pathlib
import re
import threading
import urllib.request
from datetime import datetime, timezone

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Safari/537.36")

ROOT = pathlib.Path(__file__).parent

# Потолок Pillow на размер картинки. По умолчанию он 178 Мпикс: файл
# крупнее считается попыткой исчерпать память, и открывать его Pillow
# отказывается. Для чужих файлов это разумно, для наших нет — сканы мы
# скачали сами из библиотеки. В «Донских делах» (bv0000008) стр. 530 —
# складень, при 400 dpi это 11478×17056, почти 196 Мпикс, и на нём
# падала бинаризация. Потолок поднят, но не снят совсем: битый
# заголовок с невозможным размером должен ловиться по-прежнему.
BIG_SCAN_PIXELS = 400_000_000


def allow_big_scans() -> None:
    """Разрешить Pillow открывать наши большие сканы.

    Зовётся в начале всякой команды, которая открывает страницу
    картинкой (prep, rescue, crop). Импорт Pillow здесь ленивый: он
    нужен не всем — `catalog.py` и `find.py` работают по тексту.
    """
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = BIG_SCAN_PIXELS


def write_atomic(path, text: str) -> None:
    """Записать файл целиком или не тронуть его вовсе.

    `write_text` сначала обрезает файл до нуля, потом пишет: процесс,
    прерванный между этими шагами (Ctrl-C посреди пачки, кончилось место
    на диске), оставляет пустой или обрубленный `meta.json`, а с ним том
    перестаёт быть томом. Текст пишется рядом под временным именем и
    встаёт на место одним переименованием — оно атомарно.

    Временное имя у каждого процесса и потока своё. С общим
    `documents.json.part` две цепочки, пересобиравшие каталог разом,
    уносили файл друг у друга, и вторая падала на переименовании.
    """
    path = pathlib.Path(path)
    tmp = path.with_name(
        f"{path.name}.{os.getpid()}-{threading.get_ident()}.part")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except BaseException:       # и Ctrl-C тоже: обрубок под ногами не нужен
        tmp.unlink(missing_ok=True)
        raise


def doc_base(base_url: str) -> str:
    """URL документа без хвоста вьюера: .../bv0000410/view/ → .../bv0000410.

    Ссылку берут из адресной строки, а там открыта страница просмотра.
    С «/view» на конце документ звался бы «view», а запросы уходили бы в
    /bv0000410/view/page/sizes — сервер отвечает на это 500.
    """
    m = NODE_URL.match(base_url)
    if m:
        # Хвост «-166-1915» сайт приписывает для красоты, открывает и без него.
        return f"{LIBRARIES[8]}/ru/nodes/{int(m.group(1))}"
    u = base_url.rstrip("/")
    return u[:-len("/view")] if u.endswith("/view") else u


def doc_id(base_url: str) -> str:
    """Идентификатор документа — последний сегмент URL: bv0000407.

    У historyrussia.org в адресе голый номер узла, и идентификатор
    собирается из него: /ru/nodes/71706 → pn00071706.
    """
    m = NODE_URL.match(base_url)
    if m:
        return f"pn{int(m.group(1)):08d}"
    return doc_base(base_url).rsplit("/", 1)[-1]


# Префиксы библиотеки: две буквы перед семизначным номером. Ряды у них
# разные — книги, памятные книжки, газета, приказы и справочники,
# журналы, редкая книга, речи, — но идентификатор устроен одинаково.
# Список здесь один на всех: пока он был переписан руками в audit.py,
# journal.py и prune.py, взятый в работу «Донской календарь на 1875
# год» (bx0000486) вышел для аудита папкой с неправильным именем, а
# ссылка на него в вердикте соседнего дела не стала бы ссылкой.
PREFIXES = ("bv", "ot", "pn", "bx", "by", "pm", "br", "bc")

# Библиотек три, и различает их длина номера: ДГПБ нумерует семью
# цифрами, РНБ — девятью, а восемь — это «Газеты периода Первой мировой
# и Гражданской войн» (newspapers.historyrussia.org): номер узла на сайте,
# дополненный нулями слева, pn00071706 — это /ru/nodes/71706. Там лежат
# номера «Ведомостей» 1915 и 1917 годов, которых в ДГПБ нет.
# РНБ: Из РНБ взят «Вольный Дон» (pn000170045 —
# pn000170089, ноябрь — декабрь 1917): так «Ведомости» назывались после
# переименования, и в донской библиотеке этих месяцев нет. Девять цифр
# стоят в выражении первыми, иначе от pn000170045 откусывалось бы семь.
LIBRARIES = {7: "https://vivaldi.dspl.ru", 9: "https://vivaldi.nlr.ru",
             8: "https://newspapers.historyrussia.org"}
DOC_ID = re.compile(r"(?:%s)(?:\d{9}|\d{8}|\d{7})" % "|".join(PREFIXES))
NODE_URL = re.compile(
    r"https?://newspapers\.historyrussia\.org/(?:ru/)?nodes/(\d+)")


def library_of(ident: str) -> str:
    """Адрес библиотеки, в которой лежит документ: по длине номера."""
    return LIBRARIES[len(ident) - 2]


def base_of(ident: str) -> str:
    """Адрес документа без хвоста вьюера — то, что лежит в meta.json."""
    site = library_of(ident)
    if len(ident) - 2 == 8:
        return f"{site}/ru/nodes/{int(ident[2:])}"
    return f"{site}/{ident}"


def view_url(base_url: str) -> str:
    """Адрес, по которому документ открывают глазами."""
    return base_url if NODE_URL.match(base_url) else f"{base_url}/view/"


def page_url(meta: dict, page) -> str:
    """Ссылка на страницу документа.

    Вьюер historyrussia.org номера страницы в адресе не понимает, поэтому
    там ссылка ведёт прямо на скан полосы; нет её номера — на выпуск.
    """
    base = meta.get("url", "")
    if not NODE_URL.match(base):
        return f"{base}/view/?#page={page}"
    ids = meta.get("page_ids") or []
    if str(page).isdigit() and 1 <= int(page) <= len(ids):
        return f"{LIBRARIES[8]}/pages/{ids[int(page) - 1]}/zooms/{meta['zoom']}"
    return base


# Тома лежат не в корне, а в vol/<префикс>/<сотня>/: pn0024268 —
# vol/pn/00242/pn0024268. Пока все полторы тысячи выпусков газеты стояли
# в корне рядом со скриптами, GitHub показывал из корня только первую
# тысячу записей, а скрипты терялись среди папок. Сотня — первые пять
# цифр номера, так в одной папке не бывает больше ста томов.
VOL = "vol"
DOC_GLOB = f"{VOL}/*/*/*/meta.json"


def doc_rel(ident: str) -> str:
    """Путь тома от корня проекта: vol/pn/00242/pn0024268."""
    return f"{VOL}/{ident[:2]}/{ident[2:7]}/{ident}"


def doc_dir(ident: str) -> pathlib.Path:
    return ROOT / doc_rel(ident)


def fetch_title(base_url: str) -> str:
    """Заголовок документа из вьюера.

    Берём data-title у <app-root>: там чистое название, тогда как в
    <title> ещё приклеены имя библиотеки и слово Vivaldi.

    historyrussia.org подписывает выпуск «9 / 1915», без газеты и даты, и
    заголовок берётся из каталога, куда он записан по самому скану.
    """
    if NODE_URL.match(base_url):
        ident = doc_id(base_url)
        for line in (ROOT / "catalog.jsonl").read_text(
                encoding="utf-8").splitlines():
            rec = json.loads(line) if ident in line else {}
            if rec.get("id") == ident and rec.get("title"):
                return rec["title"]
        raise SystemExit(f"{ident}: нет заголовка в catalog.jsonl — на сайте "
                         "нет даты выпуска, допишите её по скану")
    req = urllib.request.Request(f"{base_url.rstrip('/')}/view/",
                                 headers={"User-Agent": UA})
    # Вьюер в медленные дни отвечает те же 50-60 с, что и лист (21 ноября
    # 2026 г. — 53-59 с), и жёсткие 60 с роняли весь run.py: таймаут
    # поднимается вместе с VIVALDI_TIMEOUT из fetch.py.
    timeout = max(60, int(os.environ.get("VIVALDI_TIMEOUT", "30")))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        html = r.read().decode("utf-8", "replace")
    m = re.search(r'<app-root[^>]*\bdata-title="([^"]*)"', html)
    if m:
        return html_lib.unescape(m.group(1)).strip()
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return (html_lib.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            if m else "(без названия)")


def load_meta(ident: str) -> dict:
    p = doc_dir(ident) / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# Год документа: сначала поле `год` в meta.json, потом заголовок.
#
# Год нужен затем, что номер дела в библиотеке хронологии не знает —
# bv0000407 это 1897-й, а bv0000392 — 1888-й, — и журнал раскладывает
# документы по годам, а не по номерам. Обычно год стоит в заголовке
# («...на 1893 год»), и его оттуда и берут. Но справочники без года на
# обложке существуют: «Новочеркасск: справочная книжка» датируется
# только по содержанию — по цензурному разрешению и по тому, кто в ней
# назван в должности. Такой год проставляется в meta.json руками, и он
# главнее заголовка: заголовок о годе просто молчит.
YEAR = re.compile(r"\b(1[6-9]\d\d)\b")
# Две даты в заголовке — «1738-1916 гг.», «за 1909-1910 год», «1895-96»,
# «за 1907 и 1908 г.г.» — документ помечается второй: так решила
# пользовательница 2 октября 2026 г. Сводка за период тогда стоит там,
# где период кончается, а отчёт за учебный год — в году, когда он сдан.
YEAR_RANGE = re.compile(
    r"\b(1[6-9]\d\d)(?=\s*(?:[-–—]|\sи\s)\s*(1[6-9]\d\d|\d\d)\b(?!\d)"
    r"|,\s*(1[6-9]\d\d)\b)")


def title_year(title: str) -> int | None:
    last = None
    for m in YEAR_RANGE.finditer(title):
        lo, hi = m.group(1), m.group(2) or m.group(3)
        y = int(hi if len(hi) == 4 else lo[:2] + hi)
        if y > int(lo):
            last = y
    if last:
        return last
    m = YEAR.search(title)
    return int(m.group(1)) if m else None


def meta_year(meta: dict) -> int | None:
    if meta.get("год"):
        return int(meta["год"])
    return title_year(meta.get("title") or "")


def save_meta(ident: str, **fields) -> dict:
    d = doc_dir(ident)
    d.mkdir(parents=True, exist_ok=True)
    meta = load_meta(ident)
    meta.update(fields)
    write_atomic(d / "meta.json",
                 json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def log_search(ident: str, surname: str, stem: str, threshold: float, hits) -> None:
    """Дописывает запись в журнал поисков по документу.

    Формат — JSONL: дописывание атомарно и не портит уже накопленное,
    даже если процесс прервали на середине.
    """
    meta = load_meta(ident)
    pages = sorted({h.page for h in hits})
    rec = {
        "type": "search",
        "date": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "surname": surname,
        "stem": stem,
        "threshold": threshold,
        "document": meta.get("title", ""),
        "url": meta.get("url", ""),
        "pages_total": meta.get("pages"),
        "hits": len(hits),
        "exact": sum(1 for h in hits if h.cost == 0),
        "pages_with_hits": [p.replace(".txt", "").lstrip("p").lstrip("0") or "0"
                            for p in pages],
    }
    with (doc_dir(ident) / "searches.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def add_verdict(ident: str, surname: str, verdict: str,
                status: str = "unclear", confirmed=None, kin=None,
                persons=None, evidence=None) -> None:
    """Итог проверки глазами.

    Сырое число попаданий обманчиво: пять кандидатов на 'Кармазинъ'
    оказались словом 'Кармалинъ' и именем 'Харлампій'. Без явного
    вердикта журнал через месяц читается как 'фамилия найдена'.

    `confirmed` — страницы, где фамилия действительно стоит. Их нельзя
    вывести из текста вердикта: в нём номера страниц называются и у
    отклонённых кандидатов ('стр. 336 — Текучевъ'), и у находок в
    соседних томах, а журнал выделял такие номера как подтверждённые
    и подставлял к ним вырезки.

    `kin` — подмножество `confirmed`: страницы, где найден человек, чьё
    родство установлено, а не просто однофамилец. Разделять это важно:
    Могучевыхъ из ст. Кочетовской в приказах несколько семей, и журнал,
    красящий их все одинаково, обещает больше, чем известно.

    `persons` — кто именно найден: {страница: идентификатор персоны из
    persons.json}. Родство подтверждает человек, а не поиск, и «зелёная»
    страница без имени говорит только «кто-то из семьи»; с именем она
    ведёт на страницу родословной, где эта запись и пригодится.

    `evidence` — числа, на которых стоит проза вердикта (слабые страницы,
    прочитанные слои, отсеянные слова). Их пишет `verdict.py`, и по ним
    `audit.py` сверяет текст с `quality.json`.
    """
    rec = {
        "type": "verdict",
        "date": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "surname": surname,
        "status": status,          # found | absent | unclear
        "verdict": verdict,
    }
    if confirmed is not None:
        rec["confirmed"] = [str(p) for p in confirmed]
    if kin is not None:
        rec["kin"] = [str(p) for p in kin]
    if persons:
        rec["persons"] = {str(page): pid for page, pid in persons.items()}
    if evidence:
        rec["evidence"] = evidence
    with (doc_dir(ident) / "searches.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def persons() -> dict:
    """Реестр родственников из persons.json: идентификатор → имя, годы, URL.

    Файл ведётся руками, и это единственное место, где родство названо
    поимённо: сам поиск отличить Могучева от Могучева не может. Пустой
    словарь, если файла нет, — журнал тогда просто не подписывает находки.
    """
    p = ROOT / "persons.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("люди", {})


def documents() -> list:
    """Все документы: папка с meta.json под vol/ — это документ."""
    return sorted(meta.parent.name for meta in ROOT.glob(DOC_GLOB))


def read_log(ident: str) -> list:
    p = doc_dir(ident) / "searches.jsonl"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def latest_verdicts(ident: str) -> dict:
    """Последний вердикт по каждой фамилии.

    Вердикты дописываются, а не переписываются: перепроверка добавляет
    строку. Читателя интересует последняя — прежние остаются историей
    и не должны, например, удерживать от чистки страницы, которые
    новый вердикт уже отвёл.
    """
    return {r["surname"]: r for r in read_log(ident) if r.get("type") == "verdict"}


def print_log(ident: str) -> None:
    log = read_log(ident)
    meta = load_meta(ident)
    print(f"{meta.get('title', ident)}")
    print(f"{meta.get('url', '')}   страниц: {meta.get('pages', '?')}\n")
    if not log:
        print("по этому документу ещё ничего не искали")
        return

    verdicts = {r["surname"]: r for r in log if r.get("type") == "verdict"}
    searches = [r for r in log if r.get("type", "search") == "search"]

    # как и в journal.html — последний прогон по каждой фамилии
    latest = {}
    for r in searches:
        latest[r["surname"]] = r
    searches = sorted(latest.values(), key=lambda r: r["date"])

    print(f"{'дата':17} {'фамилия':14} {'кандидатов':>10}  страницы")
    for r in searches:
        when = r["date"][:16].replace("T", " ")
        pages = ", ".join(r["pages_with_hits"][:10]) or "—"
        if len(r["pages_with_hits"]) > 10:
            pages += f" … (+{len(r['pages_with_hits']) - 10})"
        print(f"{when:17} {r['surname']:14} {r['hits']:>10}  {pages}")
        if r["surname"] in verdicts:
            print(f"{'':17} └─ проверено: {verdicts[r['surname']]['verdict']}")
