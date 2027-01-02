#!/usr/bin/env python3
"""Скачивание страниц из Vivaldi (vivaldi.dspl.ru и другие установки).

API вьюера, найденный в его же JS (объект RouteConstants в main.js):
    /page/sizes                  -> [{"Page":1,"Size":{...}}, ...]
    /page/{n}/image/{dpi}        -> JPEG целой страницы, без тайлов
    /search/{query}              -> полнотекстовый поиск (пуст, если нет OCR)

Третья библиотека, newspapers.historyrussia.org, устроена иначе: номера
страниц узла лежат в самой странице (вызов initDocview), а скан отдаёт
/pages/{номер}/zooms/{масштаб} — см. `node_info`.

Складывает в <идентификатор>/scans/ и записывает meta.json.
Возобновляемо: уже лежащие файлы пропускаются.
"""

import argparse, http.client, io, json, os, pathlib, re, socket, sys, threading, time
import urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

from docstore import (LIBRARIES, NODE_URL, UA, doc_base, doc_dir, doc_id,
                      fetch_title, load_meta, save_meta, view_url)


def parse_pages(spec: str):
    out = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return sorted(set(out))


class Stalled(OSError):
    """Попытка съела весь отведённый ей срок целиком."""


def _watchdog(conn, deadline, stalled):
    """Потолок на всю попытку, а не на отдельное чтение сокета.

    Таймаута `urlopen` для этого мало: он ограничивает одну операцию с
    сокетом, поэтому соединение, отдающее по байту раз в минуту, живёт
    вечно. На стр. 313 bv0000391 так и вышло — процесс 16 минут простоял
    в SSL-чтении заголовков ответа, пока curl брал ту же страницу за две
    секунды.

    Раньше срок держал SIGALRM, но сигналы ставятся только из главного
    потока, так что в пуле защита пропадала — а качаем мы теперь именно
    в пуле. Сторожевой таймер вместо этого рвёт сам сокет: shutdown()
    будит чтение, заблокированное в другом потоке, и оно падает обычным
    OSError, то есть попадает в общий разбор ниже и приводит к повтору.
    """
    def cut():
        stalled.set()
        try:
            if conn.sock is not None:
                conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass            # успели закрыть сами — сторожу больше нечего рвать

    t = threading.Timer(deadline, cut)
    t.daemon = True
    t.start()
    return t


# Сервер библиотеки временами отвечает по 40-60 с на каждый лист (12 ноября
# 2026 г. так шло больше получаса) — тогда таймаут поднимается переменной
# VIVALDI_TIMEOUT, сторож обрыва берёт вдвое больше.
TIMEOUT = int(os.environ.get("VIVALDI_TIMEOUT", "30"))


def get(url, referer, retries=5, timeout=TIMEOUT, deadline=2 * TIMEOUT):
    """Скачать с повторами.

    Ловим OSError целиком, а не URLError: сброс соединения приходит
    как ConnectionResetError, который URLError не является, и на длинном
    прогоне одна такая осечка иначе убивает всю оставшуюся работу.
    """
    u = urllib.parse.urlsplit(url)
    cls = (http.client.HTTPSConnection if u.scheme == "https"
           else http.client.HTTPConnection)
    path = u.path + (f"?{u.query}" if u.query else "")
    headers = {"User-Agent": UA, "Referer": referer}

    # Прямое http.client не смотрит на HTTPS_PROXY, в отличие от urllib, и
    # там, где наружу пускают только через прокси (облачная сессия), сайт
    # отвечал 403, хотя curl той же страницы получал. Туннель — CONNECT.
    proxy = urllib.request.getproxies().get(u.scheme)
    if proxy and urllib.request.proxy_bypass(u.hostname):
        proxy = None

    for attempt in range(retries):
        if proxy:
            p = urllib.parse.urlsplit(proxy)
            conn = cls(p.hostname, p.port, timeout=timeout)
            conn.set_tunnel(u.netloc)
        else:
            conn = cls(u.netloc, timeout=timeout)
        stalled = threading.Event()
        guard = _watchdog(conn, deadline, stalled)
        try:
            conn.request("GET", path, headers=headers)
            r = conn.getresponse()
            if r.status != 200:
                raise OSError(f"HTTP {r.status} {r.reason}")
            return r.read()
        except (OSError, http.client.HTTPException) as e:
            # OSError — URLError, ConnectionResetError, таймауты. Обрыв тела
            # ответа на середине приходит как IncompleteRead, а он не OSError:
            # 4 ноября 2026 г. так упал весь прогон pn0001286 без единого повтора.
            if attempt == retries - 1:
                if stalled.is_set():
                    raise Stalled(f"нет ответа за {deadline} с") from e
                raise
            time.sleep(min(2 ** attempt, 15))   # библиотека маленькая, не давим
        finally:
            guard.cancel()
            conn.close()


# Самый крупный скан historyrussia.org — около 2000 точек в ширину, а та
# же газета в ДГПБ — 3500. Ленты и колонки (rescue.py, stripes.py) нарезаны
# в точках под ДГПБ, и на мелком скане в ленту попадало бы вдвое больше
# строк. Поэтому скан увеличивается вдвое ещё при скачивании.
NODE_SCALE = 2
NODE_DPI = 130                  # так записано в самих файлах сайта


def node_info(html: str) -> dict:
    """Страницы узла historyrussia.org: их номера и самый крупный масштаб."""
    m = re.search(r"initDocview\(\s*", html)
    if not m:
        raise SystemExit("на странице выпуска нет просмотрщика (initDocview)")
    data = json.JSONDecoder().raw_decode(html, m.end())[0]
    return {"page_ids": [p["id"] for p in data["pages"]],
            "zoom": len(data["zooms"]) - 1}


def enlarge(data: bytes, scale: int = NODE_SCALE) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("L")
    out = io.BytesIO()
    im.resize((im.width * scale, im.height * scale),
              Image.Resampling.LANCZOS).save(out, "JPEG", quality=92)
    return out.getvalue()


def page_image(meta: dict, n: int) -> bytes:
    """Скан страницы n документа, описанного в meta (url, dpi, page_ids)."""
    base = meta["url"]
    if NODE_URL.match(base):
        return enlarge(get(f"{LIBRARIES[8]}/pages/{meta['page_ids'][n - 1]}"
                           f"/zooms/{meta['zoom']}", base))
    return get(f"{base}/page/{n}/image/{meta.get('dpi', 400)}", view_url(base))


def page_count(base):
    return len(json.loads(get(f"{base}/page/sizes", f"{base}/view/")))


def ensure_page(ident: str, n: int) -> pathlib.Path:
    """Вернуть скан страницы, дотянув его, если он был выброшен.

    Благодаря этому сканы можно считать кэшем, а не данными: любой
    инструмент, которому нужна картинка, получит её независимо от того,
    чистили каталог или нет.
    """
    meta = load_meta(ident)
    dst = doc_dir(ident) / "scans" / f"p{n:04d}.jpg"
    if dst.exists() and dst.stat().st_size > 1024:
        return dst
    if not meta.get("url"):
        raise SystemExit(f"{ident}: в meta.json нет url, страницу не дотянуть")
    dst.parent.mkdir(parents=True, exist_ok=True)
    print(f"  страница {n} отсутствует — качаю заново…", file=sys.stderr)
    dst.write_bytes(page_image(meta, n))
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base", help="напр. https://vivaldi.dspl.ru/bv0000407")
    ap.add_argument("--dpi", type=int, default=400)
    ap.add_argument("--first", type=int, default=1)
    ap.add_argument("--last", type=int)
    ap.add_argument("--pages", help="только эти страницы: 179,494,500-505")
    ap.add_argument("--delay", type=float, default=0.5,
                    help="пауза после каждой страницы, сек (на каждый поток)")
    ap.add_argument("--workers", type=int, default=4,
                    help="сколько страниц тянуть одновременно")
    a = ap.parse_args()

    base = doc_base(a.base)
    ident = doc_id(base)
    if NODE_URL.match(base):
        node = node_info(get(base, base).decode("utf-8", "replace"))
        total, a.dpi = len(node["page_ids"]), NODE_DPI
    else:
        node, total = {}, page_count(base)
    last = min(a.last or total, total)

    out = doc_dir(ident) / "scans"
    out.mkdir(parents=True, exist_ok=True)
    meta = {"url": base, "dpi": a.dpi, **node}
    save_meta(ident, title=fetch_title(base), pages=total, **meta)

    wanted = parse_pages(a.pages) if a.pages else range(a.first, last + 1)
    print(f"{ident}: страниц {total}; качаем {len(list(wanted))} шт. @ {a.dpi} dpi")
    # Узкое место — не мы, а сервер: одна страница в 700 КБ приходит за 12 с
    # (57 КБ/с), при этом стороннее соединение получает свою за те же 12 с и
    # основной цикл не замедляет. Душат каждое соединение по отдельности, а не
    # клиента целиком, поэтому потоки складываются почти линейно: 513 страниц
    # это два часа в одиночку и полчаса вчетвером.
    todo = [n for n in wanted
            if not ((out / f"p{n:04d}.jpg").exists()
                    and (out / f"p{n:04d}.jpg").stat().st_size > 1024)]
    skipped = len(list(wanted)) - len(todo)
    done = 0
    failed = []
    lock = threading.Lock()

    def fetch_one(n):
        nonlocal done
        dst = out / f"p{n:04d}.jpg"
        try:
            data = page_image(meta, n)
        except (OSError, http.client.HTTPException) as e:
            # Одна безнадёжная страница не должна ронять прогон на сотни
            # страниц: запоминаем и идём дальше, добрать можно повтором.
            with lock:
                failed.append(n)
            print(f"  стр. {n}: не удалось ({e})", file=sys.stderr)
            return
        # Пишем через временное имя: оборванный на середине процесс иначе
        # оставит обрезанный JPEG, который пройдёт проверку по размеру и
        # молча испортит распознавание.
        tmp = dst.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(dst)
        with lock:
            done += 1
            if done % 25 == 0:
                print(f"  {done}/{len(todo)}  скачано {done}, пропущено {skipped}",
                      file=sys.stderr)
        time.sleep(a.delay)

    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        list(pool.map(fetch_one, todo))

    if failed:
        print(f"НЕ СКАЧАНЫ {len(failed)} стр.: "
              f"{','.join(map(str, failed))}\n  добрать: fetch.py {base} "
              f"--pages {','.join(map(str, failed))}")
    print(f"готово: скачано {done}, уже было {skipped}, ошибок {len(failed)}")


if __name__ == "__main__":
    main()
