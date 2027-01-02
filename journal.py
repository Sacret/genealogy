#!/usr/bin/env python3
"""Сводный журнал поисков по всем документам -> journal.html в корне.

HTML здесь — представление, а не хранилище. Источник истины остаётся
в <документ>/searches.jsonl: дописывание в него атомарно и переживает
обрыв процесса, тогда как перезапись общего файла — нет. Журнал
пересобирается целиком при каждом поиске.
"""

import base64
import functools
import hashlib
import html
import json
import pathlib
import re
from collections import OrderedDict

import boxes
import docstore
import events
from docstore import (ROOT, documents, latest_verdicts, load_meta,
                      meta_year, persons as roster, read_log)

STATUS = {
    "found":   ("найдена",      "ok"),
    "absent":  ("не найдена",   "no"),
    "unclear": ("неясно",       "wait"),
    "pending": ("не проверена", "todo"),
}

# «Неясно» и «не проверена» — разные итоги, хотя цвет у них один. Первый —
# вердикт: скан просмотрен, а ответа он не дает (в bv0000632 листы с нужной
# буквой в скан не попали). Второй — поиск, по которому вердикта нет вовсе.
# Пока оба звались «не проверена», проверенный до последнего листа том
# стоял в журнале рядом с нетронутыми.

# Найденная фамилия ещё не значит найденный предок. Могучевыхъ из одной
# станицы в приказах несколько семей, и зелёный на всех разом обещает
# родство там, где его никто не устанавливал. Поэтому находка красится
# по полю `kin` вердикта: зелёным — только названные там страницы.
KIN_LABEL  = "найдена, родство подтверждено"
MAYBE_LABEL = "найдена, родство не установлено"

SITE_URL = "https://sacret.github.io/genealogy/"
SITE_TITLE = "Журнал генеалогических поисков"
SITE_DESCRIPTION = ("Исторические документы: какие фамилии по каким "
                    "делам уже проверены.")
SOCIAL_IMAGE_URL = SITE_URL + "og-image.jpg"
# Знак сайта для превью ссылок: тот же ять, что в favicon.ico, 256×256.
LOGO_URL = SITE_URL + "logo.png"

# Подтверждённое родство — это всегда чей-то предок поимённо, и журнал
# называет его и уводит на страницу родословной (persons.json). Иначе
# зелёная строка сообщает только «кто-то из семьи», а вопрос «кто именно
# и что о нём уже известно» остаётся без ответа ровно там, где на него
# есть ответ.
#
# Имя стоит в свёрнутой сводке и под вырезкой — то есть там, где итог
# читается сразу, и там, где находка видна глазом. В развёрнутой строке
# его нет: рядом с вердиктом человек и так назван, а третья ссылка на то
# же самое только загромождала бы разбор.

CSS = """
:root {
  --bg: #faf8f5; --card: #fff; --ink: #1c1a17; --dim: #6b6560;
  --line: #e3ddd4; --accent: #7a4a2b;
  --ok-bg: #e6f0e4; --ok-ink: #2f5c28;
  --maybe-bg: #e0eaf3; --maybe-ink: #2c5578;
  --no-bg: #ece9e5; --no-ink: #6b6560;
  --wait-bg: #f7ecd8; --wait-ink: #8a5f18;
  --q-bg: #ffe08a;
  --bar: rgba(250, 248, 245, .86);
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #171513; --card: #201d1a; --ink: #ece7e0; --dim: #9a918a;
    --line: #322d28; --accent: #d09a6e;
    --ok-bg: #1f3320; --ok-ink: #9ed095;
    --maybe-bg: #1b2b39; --maybe-ink: #8fbede;
    --no-bg: #2a2622; --no-ink: #9a918a;
    --wait-bg: #3a2e18; --wait-ink: #e0b463;
    --q-bg: #6b5212;
    --bar: rgba(23, 21, 19, .88);
  }
}
* { box-sizing: border-box; }
/* Набранное в поле поиска подсвечивается в видимых делах — см. lightUp. */
::highlight(q) { background: var(--q-bg); color: inherit; }
body {
  margin: 0; padding: 40px 24px 80px; background: var(--bg); color: var(--ink);
  font: 15px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}
.wrap { max-width: 1000px; margin: 0 auto; }
/* Уголок со ссылкой на репозиторий — как в Sacret/game, только цвет свой:
   фон уголка — акцент журнала, осьминог — цвет страницы, так что в тёмной
   теме он перекрашивается сам. Стоит он в шапке, но пока шапка в потоке,
   она не позиционирована, и уголок висит в углу окна. Позиционирована сама
   ссылка, а не картинка в ней: иначе пустая ссылка стояла бы в шапке
   строкой. */
.github-corner { position: absolute; top: 0; right: 0; line-height: 0; }
.github-corner svg { display: block; border: 0;
                     fill: var(--accent); color: var(--bg); }
.github-corner:hover .octo-arm { animation: octocat-wave 560ms ease-in-out; }
@keyframes octocat-wave {
  0%, 100% { transform: rotate(0); }
  20%, 60% { transform: rotate(-25deg); }
  40%, 80% { transform: rotate(10deg); }
}
@media (max-width: 500px) {
  .github-corner:hover .octo-arm { animation: none; }
  .github-corner .octo-arm { animation: octocat-wave 560ms ease-in-out; }
}
h1 { font-size: 26px; font-weight: 600; margin: 0 0 4px; letter-spacing: -.01em;
     display: flex; align-items: center; gap: 11px; }
/* Ять сохранён со скруглением и полем внутри favicon.ico,
   поэтому здесь ни рамки, ни радиуса не нужно. В ICO есть размер 64 px,
   чтобы при показе в 32 px на retina засечки не мылились. */
h1 .mark { width: 32px; height: 32px; flex: none; }
.sub { color: var(--dim); margin: 0 0 28px; font-size: 14px; }

.stats { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 28px; }
.stat {
  background: var(--card); border: 1px solid var(--line); border-radius: 10px;
  padding: 12px 18px; min-width: 108px;
}
.stat b { display: block; font-size: 24px; font-weight: 600; letter-spacing: -.02em; }
.stat span { color: var(--dim); font-size: 12px; text-transform: uppercase;
             letter-spacing: .06em; }

/* Телефон: шесть счётчиков ложатся сеткой по два в ряд. Строкой они
   разбиваются по длине подписи — «поисков» и «не проверено» выходят
   разной ширины, и ряды не совпадают краями. В сетке колонки равны,
   а число под ними всё равно читается слева. */
@media (max-width: 700px) {
  .stats { display: grid; grid-template-columns: 1fr 1fr; }
  .stat { min-width: 0; }
}

#filter {
  width: 100%; padding: 11px 14px; margin-bottom: 10px; font: inherit;
  background: var(--card); color: var(--ink);
  border: 1px solid var(--line); border-radius: 9px;
}
#filter:focus { outline: 2px solid var(--accent); outline-offset: -1px; }

/* Фильтр по итогу. Чипы повторяют цвета итоговых пузырей — серый,
   синий, зелёный, — чтобы связь «нажал этот цвет — остались такие
   строки» читалась без подписи. Невыбранный чип приглушён, но не
   обесцвечен: цвет и есть его смысл. */
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0; }
.badge.chip {
  font-family: inherit; font-size: 12.5px; line-height: 1.4; cursor: pointer;
  padding: 5px 13px; border: 1px solid transparent; opacity: .75;
}
.badge.chip:hover { opacity: .92; }
.badge.chip[aria-pressed=true] { opacity: 1; border-color: currentColor; }
.badge.chip:focus-visible { outline: 2px solid var(--accent);
                            outline-offset: 2px; }
.badge.chip .n { opacity: .7; margin-left: 6px;
                 font-variant-numeric: tabular-nums; }
/* Чип, под который при наборе фамилии не осталось ни одной строки.
   Не убираем и не запираем: нажатый чип, ушедший в ноль, иначе было бы
   нечем отжать. Правило стоит последним — оно должно перебивать и
   :hover, и нажатое состояние, а вес у всех трёх одинаковый. */
.badge.chip.zero { opacity: .35; }

/* Подпись для читалки: с глаз уведена, из дерева доступности — нет.
   display: none выкинул бы её и оттуда. */
.sr { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0;
      overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }

/* Узкое окно: подпись уходит вся, остаются цвет и число. Три чипа со
   словами занимают здесь больше строки, а цвет в журнале и так значит
   ровно это — он назван в подписи под полосой лет и красит каждый итог
   в таблице. Чем чип был, говорят title и подпись для читалки. */
@media (max-width: 700px) {
  .badge.chip .lbl { display: none; }
  .badge.chip .n { margin-left: 0; opacity: 1; min-width: 1.6em;
                   display: inline-block; text-align: center; }
}

/* Сколько строк осталось после фильтра. Пока фильтр не тронут, строки
   нет вовсе: без фильтра это число уже стоит в счётчиках наверху. */
.count { display: none; color: var(--dim); font-size: 13px;
         margin: 12px 0 0; }
.count.on { display: block; }
.count b { color: var(--ink); font-weight: 600;
           font-variant-numeric: tabular-nums; }

/* Шапка. Отступ снизу — полем, а не полями детей: иначе нижний margin
   чипов схлопывался бы наружу и не попадал в offsetHeight, по которому
   распорка держит место уехавшей шапки. */
.bar { padding-bottom: 26px; }
.barspace { height: 0; }

/* Прокрученная шапка: садится сверху и сжимается в две строки — знак с
   названием и счётчики, под ними поиск с фильтром. Полоса лет, подзаголовок
   и подпись под полосой уходят: это чтение, а не управление, и на них
   возвращаются наверх. Поле поиска и чипы здесь те же самые, не копия, —
   второе поле пришлось бы синхронизировать с первым, а вместе с ним и
   фокус, и каретку. */
.bar.stuck {
  position: fixed; top: 0; left: 0; right: 0; z-index: 60;
  margin: 0; padding: 9px 24px 10px;
  background: var(--bar); border-bottom: 1px solid var(--line);
  backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
}
/* Шапка растянута по окну, содержимое — по колонке, как всё остальное. */
.bar.stuck > .barmain, .bar.stuck > .bartools {
  max-width: 1000px; margin: 0 auto;
}
.bar.stuck .sub, .bar.stuck .years, .bar.stuck .years-note { display: none; }

.bar.stuck .barmain { display: flex; align-items: center; gap: 14px;
                      min-width: 0; }
.bar.stuck h1 { font-size: 15px; margin: 0; gap: 8px; white-space: nowrap;
                flex: none; }
.bar.stuck h1 .mark { width: 20px; height: 20px; }
/* Шесть счётчиков в строку на телефон не встают. Полоса прокручивается
   вбок — сама, без полосы прокрутки: обрезать нечего, все шесть нужны. */
.bar.stuck .stats {
  display: flex; flex: 1; min-width: 0; margin: 0; gap: 6px; flex-wrap: nowrap;
  overflow-x: auto; scrollbar-width: none;
}
.bar.stuck .stats::-webkit-scrollbar { display: none; }
.bar.stuck .stat {
  display: flex; align-items: baseline; gap: 5px; flex: none;
  min-width: 0; padding: 0; border: none; background: none;
}
.bar.stuck .stat b { display: inline; font-size: 14px; }
.bar.stuck .stat span { font-size: 12px; text-transform: none;
                        letter-spacing: 0; }
.bar.stuck .stat + .stat::before { content: '·'; color: var(--dim);
                                   opacity: .55; margin-right: 6px; }

.bar.stuck .bartools { display: flex; align-items: center; gap: 10px;
                       margin-top: 8px; }
/* Поле не ужимается ниже читаемого: на телефоне чипам есть куда деться —
   они прокручиваются вбок, — а полю ввода некуда. */
.bar.stuck #filter { flex: 1 1 180px; min-width: 150px; max-width: 360px;
                     margin: 0; padding: 7px 12px; font-size: 14px; }
.bar.stuck .chips { flex: 0 1 auto; margin: 0; flex-wrap: nowrap;
                    overflow-x: auto; scrollbar-width: none; padding: 2px 0; }
.bar.stuck .chips::-webkit-scrollbar { display: none; }
.bar.stuck .chip { flex: none; }
/* В севшей шапке строка одна на всё — поле, чипы и счётчик остатка, — и
   хвост про родство в неё не входит ни при какой ширине: набранная
   фамилия добавляет счётчик, а широкое окно тут же отдаёт лишнее место
   полю ввода. Слово «найдена» и число говорят главное, остальное
   досказывает цвет; целиком подпись стоит в развёрнутой шапке. */
.bar.stuck .chip .tail { display: none; }
.bar.stuck .count { margin: 0 0 0 auto; white-space: nowrap; }
/* Узкое окно: сколько осталось — сказано и в самих чипах, а название
   рядом со знаком не нужно, знак и есть название. */
@media (max-width: 760px) { .bar.stuck .count { display: none; } }
@media (max-width: 520px) { .bar.stuck h1 .name { display: none; } }
/* Севшая шапка уносит уголок с собой, сжатым до верхней строки: во всю
   высоту двухэтажной шапки он вышел бы больше, чем был. Нижнюю строку он
   почти не задевает, а верхнюю, пока колонка доходит до угла, отодвигаем:
   её счётчики прокручиваются и под уголок уходили бы. */
.bar.stuck .github-corner svg { width: 48px; height: 48px; }
@media (max-width: 1112px) { .bar.stuck > .barmain { padding-right: 32px; } }

/* Семь сотен дел на одной странице — это семь сотен вёрсток при
   открытии, а на экране помещается два-три дела. Браузеру разрешено
   пропускать то, что за экраном, и держать его высоту по оценке; дойдя
   до дела, он верстает его по-настоящему и запоминает настоящий размер —
   за это отвечает `auto` в contain-intrinsic-size.

   Оценка — это рост свёрнутой карточки (137-183 px на сентябрь 2026-го,
   середина — 156) и строки списка (26-27 px): такими они и стоят, пока
   таблицу не развернут, а развёрнутую браузер запомнит настоящей.
   Врать оценке нельзя вдвое: завышенная на две сотни пикселей карточка
   удлиняла страницу на десять тысяч, и полоса прокрутки обещала журнал
   в полтора раза длиннее, чем он есть.

   Пропущенное остаётся в DOM: фильтр в шапке считает его наравне с
   прочим, а поиск браузера по странице (Ctrl+F) находит и раскрывает. */
.doc { margin-bottom: 34px;
       content-visibility: auto; contain-intrinsic-size: auto 160px; }
.doc h2 { font-size: 17px; font-weight: 600; margin: 0 0 3px; }
.doc .meta { color: var(--dim); font-size: 13px; margin-bottom: 8px; }
.cov { font-size: 12.5px; color: var(--dim); margin-bottom: 12px;
       max-width: 80ch; line-height: 1.5; }
.cov .badge { margin-right: 6px; }
.doc .meta a { color: var(--accent); }

details.searches { margin: 0; }
details.searches summary {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 10px 14px; cursor: pointer; list-style: none;
  background: var(--card); border: 1px solid var(--line); border-radius: 10px;
}
details.searches summary::-webkit-details-marker { display: none; }
details.searches summary::before {
  content: ''; flex: none; width: 0; height: 0;
  border-left: 5px solid var(--dim);
  border-top: 4px solid transparent; border-bottom: 4px solid transparent;
  transition: transform .15s ease;
}
details.searches[open] summary::before { transform: rotate(90deg); }
details.searches summary:hover { border-color: var(--accent); }
details.searches summary:focus-visible { outline: 2px solid var(--accent);
                                         outline-offset: -1px; }
/* Раскрытая шапка срастается с таблицей в одну карточку: общий контур,
   а нижняя граница шапки работает разделителем перед строкой заголовков. */
details.searches[open] summary { border-radius: 10px 10px 0 0; }
details.searches[open] table { border-radius: 0 0 10px 10px; border-top: none; }
.sum-badge { font-weight: 600; }
.sum-count { margin-left: auto; color: var(--dim); font-size: 12.5px;
             white-space: nowrap; }

table { width: 100%; border-collapse: collapse; background: var(--card);
        border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
th { text-align: left; font-size: 11.5px; text-transform: uppercase;
     letter-spacing: .06em; color: var(--dim); font-weight: 600;
     padding: 10px 14px; border-bottom: 1px solid var(--line); white-space: nowrap; }
td { padding: 11px 14px; border-top: 1px solid var(--line); vertical-align: top; }
tr.hidden { display: none; }
.surname { font-weight: 600; white-space: nowrap; }
/* Только клетки: у `th` свой кегль, и правило для `.num` без `td`
   перебивало его по специфичности — «Кандидатов» в шапке набирался на
   полтора пункта крупнее остальных заголовков и не капителью. */
td.when, td.num { color: var(--dim); font-size: 13px; white-space: nowrap; }
.num { text-align: right; font-variant-numeric: tabular-nums; }

.badge { display: inline-block; padding: 2px 9px; border-radius: 20px;
         font-size: 12px; font-weight: 600; white-space: nowrap; }
.badge.ok { background: var(--ok-bg); color: var(--ok-ink); }
.badge.maybe { background: var(--maybe-bg); color: var(--maybe-ink); }
.badge.hit { background: var(--ok-bg); color: var(--ok-ink); }
.badge.no { background: var(--no-bg); color: var(--no-ink); }
.badge.wait, .badge.todo { background: var(--wait-bg); color: var(--wait-ink); }
.person { display: inline-block; margin-left: 7px; font-size: 12px;
          font-weight: 600; color: var(--accent); text-decoration: none;
          border-bottom: 1px dotted currentColor; }
.person:hover { border-bottom-style: solid; }
.sum-badge + .person { margin-right: 4px; }
.doclink { color: var(--accent); text-decoration: none;
           border-bottom: 1px dotted currentColor; white-space: nowrap; }
.doclink:hover { border-bottom-style: solid; }
.place { color: var(--accent); text-decoration: none;
         border-bottom: 1px dotted currentColor; }
.place:hover { border-bottom-style: solid; }
.note { color: var(--dim); font-size: 13px; margin-top: 5px; max-width: 62ch; }
/* Вердикт длинный, и в нём три разных голоса: мой пересказ, цитата из
   приказа и то, что автор выделил капслоком. Курсив и жирный разводят их
   по слоям, абзац отделяет разбор одного человека от другого. */
.note p { margin: 0 0 .7em; }
.note p:last-child { margin-bottom: 0; }
.note em { font-style: italic; color: var(--ink); }
.note strong { font-weight: 650; color: var(--ink); letter-spacing: .01em; }

.pages { font-size: 13px; }
.pages a { color: var(--accent); text-decoration: none;
           border-bottom: 1px solid transparent; }
.pages a:hover { border-bottom-color: var(--accent); }
.pages a.hit { font-weight: 700; color: var(--ok-ink); }
.pages a.maybe { font-weight: 700; color: var(--maybe-ink); }

/* Полоса лет: год с документом кликабелен и окрашен итогом, год без
   документа — пустая клетка. Пробелы в ряду приказов видно сразу, а
   именно они говорят, куда идти дальше. */
.years { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }
.year {
  min-width: 52px; text-align: center; padding: 5px 6px; border-radius: 7px;
  font-size: 12px; font-variant-numeric: tabular-nums; text-decoration: none;
  border: 1px solid var(--line); background: var(--card); color: var(--dim);
  /* Клетки тянутся по высоте самой высокой в ряду, поэтому год центруется
     внутри клетки, а не держится на отступе: иначе клетка с цифрой дел
     поднимала бы ряд, и во всех соседних год оседал бы кверху. */
  display: inline-flex; align-items: center; justify-content: center;
  line-height: 1.2;
}
a.year:hover { border-color: var(--accent); }
.year.maybe { background: var(--maybe-bg); color: var(--maybe-ink);
              border-color: transparent; }
.year.ok { background: var(--ok-bg); color: var(--ok-ink); border-color: transparent;
           font-weight: 600; }
.year.no { background: var(--no-bg); color: var(--no-ink); border-color: transparent; }
.year.wait { background: var(--wait-bg); color: var(--wait-ink);
             border-color: transparent; }
.year.gap { background: transparent; border-style: dashed; opacity: .55; }
/* Год, из которого фильтр не оставил ни одного дела. Рамка сплошная, а не
   пунктир, как у пробела: год смотрели, просто в выборку он не попал.
   Цвет итога снят — он говорил бы о делах, которых сейчас не видно. */
.year.off { background: transparent; color: var(--dim); border-color: var(--line);
            font-weight: normal; opacity: .4; pointer-events: none; }
/* Пузырь дел без года: тот же ряд, но слово вместо числа, поэтому
   без табличных цифр и с полями пошире — иначе буквы жмутся к краю. */
.year.noyear { min-width: auto; padding: 5px 10px;
               font-variant-numeric: normal; }
/* Цифра поднимается своим align-self, а не vertical-align: у флексового
   элемента vertical-align не работает вовсе, а в строке он растил бы
   строчный бокс — с этого и съезжал текст. */
.year .more { font-style: normal; font-size: 10px; opacity: .75;
              margin-left: 3px; align-self: flex-start; line-height: 1; }
/* Пустая метка года перед первым делом этого года: цель ссылки из полосы.
   Отступ сверху — чтобы заголовок дела не прилипал к краю окна, а на
   прокрученной странице ещё и не ушёл под севшую шапку: её высоту JS
   кладёт в --stuck-h. То же и для ссылок между делами, ведущих на секцию. */
.year-mark, .doc { scroll-margin-top: calc(var(--stuck-h, 0px) + 16px); }
.year-mark { height: 0; }

/* Видимая метка года — отдельно от якоря: якорь лежит снаружи блока,
   чтобы ссылка из полосы работала и при включённом фильтре, а надпись
   стоит внутри и вместе с блоком исчезает — иначе год висел бы над
   пустотой.
   Годы в журнале идут подряд, но заголовки дел названы книгами, а не
   годами, и на прокрутке ряд карточек читается как сплошной. Надпись
   размечает его на годы: в узком окне — строкой над делом, на широком
   экране — в пустом поле слева от колонки, где она ничего не двигает. */
.year-tag {
  display: flex; align-items: center; gap: 10px; margin: 0 0 12px;
  color: var(--dim); font-size: 12px; font-weight: 600;
  letter-spacing: .1em; font-variant-numeric: tabular-nums;
}
.year-tag::after { content: ''; flex: 1; height: 1px; background: var(--line); }
/* Поле слева существует, только когда колонка (1000px) и поля тела
   разошлись достаточно широко: при 1180px до края окна остаётся ещё
   с десяток пикселей, ниже — метка обрезалась бы.
   В этом поле метка ещё и едет со страницей: год стоит над первым делом,
   но принадлежит всей пачке, а пачка в иной год длиннее экрана — уехавшая
   вверх надпись оставила бы дела без года. Поэтому метка растянута на всю
   высоту блока (сверху донизу, но абсолютом — места в колонке не занимает),
   а надпись внутри липнет к верху окна, пока блок не кончится, и уходит
   вместе с последним делом года. Отступ сверху — на высоту севшей шапки,
   иначе год оказался бы под ней. В узком окне ничего этого нет: там
   надпись — строка в потоке, и липнуть ей некуда. */
@media (min-width: 1180px) {
  .year-block { position: relative; }
  .year-tag {
    display: block; position: absolute; left: -76px; top: 3px; bottom: 0;
    width: 60px; margin: 0; text-align: right; font-size: 13px;
    letter-spacing: .04em;
  }
  .year-tag::after { display: none; }
  .year-tag span { position: sticky; display: block;
                   top: calc(var(--stuck-h, 0px) + 16px); }
}
/* Блок, из которого фильтр выбрал все дела до одного: гасим и метку,
   иначе год висел бы над пустотой. Выше по специфичности правила в
   @media, так что гасит и на широком экране. */
.year-tag.off { display: none; }
.years-note { color: var(--dim); font-size: 12.5px; margin: 0 0 26px;
              max-width: 80ch; }

/* Вырезка из скана: слово, ради которого всё и делалось. Белая подложка —
   сканы серые, на тёмной теме иначе получается дыра. */
/* Пять столбцов на телефон не помещаются: минимальная ширина таблицы
   около 600 px, и вместе с ней вбок уезжает вся страница — вырезка из
   скана оказывается за краем экрана, хотя раскрывают строку именно
   ради неё. Ниже 700 px строка перестаёт быть строкой и раскладывается
   карточкой: фамилия, итог с вердиктом, страницы, а служебные числа —
   подписью внизу. Шапка там не нужна, её работу берут подписи из
   `data-l`: столбец, потерявший заголовок, иначе оставляет голое число. */
@media (max-width: 700px) {
  table, tbody { display: block; }
  thead { display: none; }
  tr { display: flex; flex-wrap: wrap; align-items: baseline;
       column-gap: 12px; row-gap: 7px; padding: 12px 14px;
       border-top: 1px solid var(--line); }
  td { display: block; flex: 1 0 100%; border-top: none; padding: 0; }
  td.surname { order: 1; font-size: 16px; }
  td.result { order: 2; }
  td.pages { order: 3; }
  td.num { order: 4; flex: 0 0 auto; text-align: left; }
  td.when { order: 5; flex: 0 0 auto; }
  td.num::before, td.pages::before { content: attr(data-l) ': ';
                                     color: var(--dim); }
}

.cropgroup { margin-top: 12px; }
.crophead { margin-bottom: 2px; }
.crop { margin-top: 8px; }
/* Ширина и высота проставлены в самой картинке, а height: auto
   возвращает пропорции, когда max-width ужимает её в узком окне. Без
   размеров подгружаемая вырезка дёргала бы страницу: она приходит
   позже текста и раздвигает его под курсором. */
.crop img { display: block; max-width: 100%; height: auto;
            border: 1px solid var(--line);
            border-radius: 8px; background: #fff; padding: 4px; }
/* Файла превью рядом не оказалось — журнал унесли от папок или вырезку
   вычистили. Кнопка, открывающая пустоту, хуже, чем её отсутствие;
   подпись остаётся и называет недостающий файл. */
.crop.gone .shot { display: none; }
.crop .cap { color: var(--dim); font-size: 12px; margin-top: 4px; }

/* Вырезка в строке — скан в натуральную величину, четыреста пикселей по
   ширине: слово видно, а написание по буквам уже нет. Клик открывает её
   поверх страницы, растянутой под окно. Открывает кнопка, а не картинка
   со слушателем: до вырезки надо доходить и с клавиатуры. */
.crop .shot { display: block; padding: 0; border: 0; background: none;
              font: inherit; cursor: zoom-in; border-radius: 8px; }
.crop .shot:focus-visible { outline: 2px solid var(--accent);
                            outline-offset: 3px; }

.lb { padding: 0; border: 1px solid var(--line); border-radius: 12px;
      background: var(--card); color: var(--ink);
      width: min(1080px, 94vw); max-width: 94vw;
      height: min(720px, 88vh); max-height: 88vh; overflow: hidden;
      box-shadow: 0 20px 60px rgba(0, 0, 0, .35); }
/* Раскладка — только открытому окну: display в правиле без [open] перебил
   бы браузерное display: none, и окно стояло бы в странице всегда. */
.lb[open] { display: flex; flex-direction: column; }
.lb::backdrop { background: rgba(0, 0, 0, .55); }
.lbbar { display: flex; align-items: center; gap: 8px; flex: none;
         padding: 10px 12px; border-bottom: 1px solid var(--line); }
.lbtitle { font-size: 14px; font-weight: 600; margin-right: auto;
           overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lbbar button, .lbbar a { font: inherit; font-size: 13px; line-height: 1.4;
       color: var(--ink); background: var(--bg); border: 1px solid var(--line);
       border-radius: 8px; padding: 4px 10px; cursor: pointer;
       text-decoration: none; }
.lbbar button:hover, .lbbar a:hover { border-color: var(--accent); }
.lbbar button:focus-visible, .lbbar a:focus-visible {
       outline: 2px solid var(--accent); outline-offset: 2px; }
.lbzoom { color: var(--dim); font-size: 12.5px; min-width: 3.6em;
          text-align: center; font-variant-numeric: tabular-nums; }
.lbstage { flex: 1; overflow: auto; background: var(--bg);
           overscroll-behavior: contain; }
.lbstage.grab { cursor: grabbing; }
/* Подложка тянется по картинке и не меньше окна: обычный блок в прокрутке
   шире себя не станет, и увеличенная вырезка обрезалась бы слева — домотать
   до её начала было бы нечем. */
.lbpad { display: inline-flex; align-items: center; justify-content: center;
         min-width: 100%; min-height: 100%; padding: 16px; }
/* Белое поле вокруг скана сделано рамкой, а не отступом, и не просто так:
   рамка вокруг найденного слова ставится в долях от картинки, а проценты
   у absolute-потомка отмеряются от padding-box — то есть изнутри border,
   но снаружи padding. С отступом рамка съезжала бы на его ширину. */
.lbshell { position: relative; display: block; background: #fff;
           border: 6px solid #fff; border-radius: 6px; overflow: hidden; }
.lbshell img { display: block; user-select: none; -webkit-user-drag: none; }

/* Найденное слово на развёрнутой странице. Цвет здесь один на обе темы и
   взят не из палитры: рамка лежит не на фоне журнала, а на скане, а скан
   белый и в тёмной теме тоже. Тень в полэкрана гасит всё, кроме рамки, —
   без неё на листе в две тысячи пикселей, ужатом до восьмисот, слово
   пришлось бы искать заново, ради чего страницу и открывали. Гасит не
   до черноты: соседние строки должны читаться, иначе окружение находки —
   список это или приказ — так и осталось бы неизвестным. */
.lbframe { position: absolute; border: 2px solid #d1452b; border-radius: 3px;
           pointer-events: none; box-shadow: 0 0 0 9999px rgba(0, 0, 0, .38); }

/* Узкое окно: заголовок уезжает под кнопки, чтобы «полный размер» и
   крестик не выдавливались за край. */
@media (max-width: 700px) {
  .lbbar { flex-wrap: wrap; }
  .lbtitle { order: 2; flex: 1 0 100%; margin-right: 0; }
  /* С переключателем страницы кнопок стало на одну больше, и на телефоне
     шапка вставала в три ряда, съедая треть окна. Уходит «полный размер»:
     та же ссылка стоит в строке журнала, под самой вырезкой. */
  #lbfull { display: none; }
}
.empty { color: var(--dim); }

/* Дела без находок: строка на дело вместо карточки. Название ведёт во
   вьюер, в скобках — читаемость и объём, то есть чего стоит само «нет».
   Скобки набраны ровным серым: подкраска по порогам бейджа в строке
   ничего не объясняла, а цвета в карточке и в списке значили разное. */
.nils { margin: 0 0 34px; }
.nil-head { margin: 0 0 4px; color: var(--dim); font-size: 11.5px;
            font-weight: 600; text-transform: uppercase; letter-spacing: .06em; }
.nils ul { margin: 0; padding: 0; list-style: none; }
/* Строк тут больше семисот, и все одинаковой высоты — одна строка в
   четырнадцать пунктов, — так что оценка почти точная и прокрутка по
   ней не врёт. Считать надо саму строку без полей: contain-intrinsic-size
   задаёт содержимое, а не рамку, и `box-sizing: border-box` на него не
   распространяется. С полной высотой (27 px вместо 21) поля прибавлялись
   к оценке ещё раз, и семьсот строк удлиняли страницу на четыре тысячи
   пикселей. */
.nil-doc { font-size: 14px; line-height: 1.45; padding: 3px 6px; margin: 0 -6px;
           border-radius: 6px;
           content-visibility: auto; contain-intrinsic-size: auto 21px;
           scroll-margin-top: calc(var(--stuck-h, 0px) + 16px); }
.nil-doc a { color: var(--ink); text-decoration: none;
             border-bottom: 1px solid var(--line); }
.nil-doc a:hover { border-bottom-color: var(--accent); }
.nil-doc .nil-meta { color: var(--dim); font-size: 13px; white-space: nowrap; }
/* Сюда ведут ссылки из вердиктов соседних дел: строка мелкая, и без
   подсветки глаз её не находит. */
.nil-doc:target { background: var(--wait-bg); }
.nil-doc.hidden, .nils.hidden { display: none; }
/* Свёрнутый список показывает первые пять дел. Под фильтром сворачивать
   нечего: оставшиеся строки — это ответ, и прятать его под кнопку нельзя,
   поэтому на время фильтра список раскрыт целиком, а кнопки нет. */
body:not(.filtering) .nils.folded .nil-doc.more { display: none; }
.nil-more { display: block; font: inherit; font-size: 13px; line-height: 1.45;
            color: var(--dim); background: none; border: 0; cursor: pointer;
            padding: 3px 0; margin-top: 2px; }
.nil-more:hover { color: var(--accent); }
.nil-more:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px;
                          border-radius: 4px; }
body.filtering .nil-more { display: none; }
footer { color: var(--dim); font-size: 13px; margin-top: 48px;
         border-top: 1px solid var(--line); padding-top: 22px; }
footer h2 { color: var(--ink); font-size: 17px; font-weight: 600;
            margin: 0 0 8px; }
footer p { max-width: 76ch; margin: 0 0 9px; }
footer .legend { margin: 14px 0 16px; padding: 0; list-style: none;
                 display: grid; gap: 7px; max-width: 82ch; }
footer .legend li { display: flex; align-items: baseline; gap: 8px; }
footer .legend .badge { flex: none; }
footer a { color: var(--accent); text-decoration: none;
           border-bottom: 1px dotted currentColor; }
footer a:hover { border-bottom-style: solid; }
footer .build { margin-top: 18px; font-size: 12px; }
@media (max-width: 520px) {
  footer .legend li { display: block; }
  footer .legend .badge { margin: 0 4px 3px 0; }
}

/* Возврат наверх: стоит в углу всегда, не появляется и не прячется по
   прокрутке — кнопка, которая то есть, то нет, заставляет искать себя
   глазами. Ниже севшей шапки по слою: окно вырезки всё равно поверх. */
.totop {
  position: fixed; right: 20px; bottom: 20px; z-index: 50;
  width: 44px; height: 44px; border-radius: 50%; padding: 0;
  display: flex; align-items: center; justify-content: center;
  background: var(--card); color: var(--accent);
  border: 1px solid var(--line); cursor: pointer;
  box-shadow: 0 2px 10px rgba(0, 0, 0, .12);
}
.totop:hover { border-color: var(--accent); }
.totop:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.totop svg { width: 18px; height: 18px; }
@media (max-width: 700px) { .totop { right: 14px; bottom: 14px; } }
"""

JS = """
const box = document.getElementById('filter');
const chips = Array.from(document.querySelectorAll('.chip'));
const count = document.getElementById('count');
const bar = document.getElementById('bar');
const space = document.getElementById('barspace');

// Ключ фильтра у строки поиска. В разметке у строки только своё —
// фамилия (data-f) и страницы (data-p), а название и номер дела берутся у
// карточки или строки списка, к которой она относится: повторённые в
// каждой строке, они занимали в журнале больше места, чем сами строки.
// `n` — то, на что строка «не найдена» отвечает без нажатого чипа, `k` —
// то же вместе с фамилией. Считается один раз и запоминается на элементе.
function keys(el) {
  if (el._k === undefined) {
    const doc = el.closest('.doc, .nil-doc');
    const head = doc && doc.querySelector('h2, a');
    const title = head ? head.textContent : (doc ? doc.firstChild.textContent : '');
    el._n = [title, doc ? doc.id : '', el.dataset.p || '']
      .join(' ').toLowerCase().trim();
    el._k = el.dataset.f + ' ' + el._n;
  }
  return el;
}

// Списки «Ничего не найдено» — отдельные файлы journal/nils-<год>.js, и
// строки в них приходят, когда до списка доходят: прокруткой, фильтром или
// ссылкой на такое дело. Файл — вызов journalNils(год, записи); подключается
// он тегом <script>, потому что журнал открывают и прямо с диска, а
// `fetch` с диска браузер не пускает.
const NIL_SHOWN = __NIL_SHOWN__;
const nilBoxes = Array.from(document.querySelectorAll('.nils[data-src]'));
window.journalNils = (key, rows) => {
  const box = nilBoxes.find(b => b.dataset.key === key);
  if (!box || box.dataset.ready) return;
  const ul = box.querySelector('ul');
  const frag = document.createDocumentFragment();
  rows.forEach(([id, title, url, bits, tags]) => {
    const li = document.createElement('li');
    li.className = 'nil-doc';
    li.id = id;
    if (url) {
      const a = document.createElement('a');
      a.href = url.includes('/nodes/') ? url : url + '/view/';
      a.target = '_blank';
      a.textContent = title;
      li.append(a);
    } else {
      li.append(title);
    }
    const meta = document.createElement('span');
    meta.className = 'nil-meta';
    meta.textContent = '(' + bits + ')';
    li.append(' ', meta);
    tags.forEach(([f, st]) => {
      const t = document.createElement('span');
      t.hidden = true;
      t.dataset.f = f.toLowerCase();
      t.dataset.s = st;
      li.append(t);
    });
    if (frag.childNodes.length >= NIL_SHOWN) li.classList.add('more');
    frag.append(li);
  });
  ul.append(frag);
  ul.style.minHeight = '';
  const extra = rows.length - NIL_SHOWN;
  if (extra > 0) {
    box.classList.add('folded');
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'nil-more';
    const label = () => {
      const folded = box.classList.contains('folded');
      more.textContent = folded ? `Ещё ${extra} ▾` : 'Свернуть ▴';
      more.setAttribute('aria-expanded', String(!folded));
    };
    more.onclick = () => { box.classList.toggle('folded'); label(); };
    label();
    ul.after(more);
  }
  box.dataset.ready = '1';
};
function loadNils(box) {
  if (!box._load) {
    box._load = new Promise(done => {
      const s = document.createElement('script');
      s.src = box.dataset.src;
      s.onload = done;
      // Файла рядом нет — журнал унесли от папки journal/. Пустое место
      // под список тогда называет недостающий файл, как и пропавшая
      // вырезка: «не загрузилось» ничего не говорит, имя файла — говорит.
      s.onerror = () => {
        box.querySelector('ul').style.minHeight = '';
        box.querySelector('.nil-head').append(' — файл '
          + box.dataset.src.split('?')[0] + ' рядом с журналом не найден');
        box.dataset.ready = 'gone';
        done();
      };
      document.head.append(s);
    });
  }
  return box._load;
}
let allNils = null;
function loadAllNils() {
  if (!allNils) allNils = Promise.all(nilBoxes.map(loadNils));
  return allNils;
}
const nilsPending = () => nilBoxes.some(b => !b.dataset.ready);
if ('IntersectionObserver' in window) {
  // С запасом в пару экранов: пока читают конец года, следующий список
  // уже на месте, и прокрутка не упирается в пустоту.
  const io = new IntersectionObserver(entries => entries.forEach(en => {
    if (en.isIntersecting) { io.unobserve(en.target); loadNils(en.target); }
  }), {rootMargin: '1500px 0px'});
  nilBoxes.forEach(b => io.observe(b));
} else {
  loadAllNils();
}

function plural(n, one, few, many) {
  if (n % 100 >= 11 && n % 100 <= 14) return many;
  const d = n % 10;
  return d === 1 ? one : d >= 2 && d <= 4 ? few : many;
}

// Оба фильтра — поле и чипы итога — сходятся здесь. Раздельные
// обработчики второй раз показывали бы строки, спрятанные первым.
// Ни одного нажатого чипа значит «любой итог», а не «никакой»: иначе
// первое же нажатие пустило бы страницу в ноль строк.
function apply() {
  const q = box.value.trim().toLowerCase();
  const on = chips.filter(c => c.getAttribute('aria-pressed') === 'true')
                  .map(c => c.dataset.s);
  const active = q || on.length;
  // Фильтр отвечает за весь журнал, а не за подгруженную часть: пока
  // списки не пришли, счёт и чипы врали бы. Поэтому сначала догружаем всё,
  // а пересчитываем, когда пришло.
  if (active && nilsPending()) {
    count.classList.add('on');
    count.textContent = 'Загружаю списки…';
    loadAllNils().then(apply);
    return;
  }
  let shown = 0;
  // Строки считаются и по одному полю тоже: число на чипе должно говорить,
  // сколько строк он оставит из набранных сейчас, а не сколько их в
  // журнале вообще. Поэтому подсчёт идёт до чипов и мимо них — иначе
  // первое же нажатие обнулило бы соседние чипы и отжать их было бы не по
  // чему.
  const tally = {};
  // Строка поиска — это и `tr` в карточке, и невидимый `span` в строке
  // дела без находок: у обоих `data-f` и `data-s`, считаются они одинаково.
  document.querySelectorAll('[data-f]').forEach(tr => {
    keys(tr);
    const hit = !q || tr._k.includes(q);
    if (hit) tally[tr.dataset.s] = (tally[tr.dataset.s] || 0) + 1;
    // Фамилия в строке «не найдена» — это то, по чему искали, а не то, что
    // есть в томе. Пока чип «не найдена» не нажат, такая строка отвечает
    // только на название, номер дела и страницы: иначе «могучев» показывал
    // бы все тома, где его искали и не нашли. Нажатый чип возвращает их
    // намеренно — «где я его уже искал» тоже законный вопрос.
    const seen = tr.dataset.s === 'no' && !on.includes('no')
      ? tr._n.includes(q) : hit;
    const hide = !seen || (on.length && !on.includes(tr.dataset.s));
    tr.classList.toggle('hidden', hide);
    if (!hide) shown++;
  });
  chips.forEach(c => {
    const n = q ? tally[c.dataset.s] || 0 : +c.dataset.n;
    c.querySelector('.n').textContent = n;
    c.classList.toggle('zero', !n);
  });
  // Метка года — одна на блок и стоит над ним, так что переезжать ей
  // никуда не нужно: фильтр, спрятавший первое дело года, просто
  // укорачивает блок сверху. Гаснет метка только у блока, из которого
  // выбрали все дела до одного. Дело, по которому ещё не искали, строк не
  // имеет вовсе — при снятом фильтре ему прятаться не за что.
  let docs = 0;
  document.querySelectorAll('.year-block').forEach(b => {
    let left = 0;
    b.querySelectorAll('.doc, .nil-doc').forEach(d => {
      const any = !active || d.querySelectorAll('[data-f]:not(.hidden)').length;
      d.style.display = any ? '' : 'none';
      if (any) { left++; docs++; }
    });
    // Подпись «ничего не найдено» гаснет вместе с последней строкой списка.
    // Без фильтра список виден всегда — и пока его строки не пришли: иначе
    // спрятанный пустой список так и не дождался бы подгрузки.
    b.querySelectorAll('.nils').forEach(n => {
      n.classList.toggle('hidden', !!active &&
        !n.querySelector('.nil-doc:not([style*="none"])'));
    });
    // Без фильтра год не гаснет: строки его списка могли ещё не прийти.
    if (!active) left = left || 1;
    const tag = b.querySelector('.year-tag');
    if (tag) tag.classList.toggle('off', !left);
    // Пузырь того же года в полосе гаснет вместе с блоком: иначе он вёл бы
    // к якорю, под которым фильтр ничего не оставил. Связь — через якорь,
    // стоящий прямо перед блоком, на него же ссылается пузырь.
    const mark = b.previousElementSibling;
    const cell = mark && mark.classList.contains('year-mark') &&
                 document.querySelector(`.years a[href="#${mark.id}"]`);
    if (cell) {
      cell.classList.toggle('off', !left);
      if (left) {
        cell.removeAttribute('aria-disabled');
        cell.removeAttribute('tabindex');
      } else {
        cell.setAttribute('aria-disabled', 'true');
        cell.setAttribute('tabindex', '-1');
      }
    }
  });
  lightUp(q);
  // Сколько осталось — и строк, и документов сразу: одна фамилия тянется
  // через десятки книг, и «12 поисков» само по себе не говорит, много это
  // документов или один. Пустой ответ называется словами: без надписи
  // фильтр, срезавший всё, выглядел бы поломкой страницы.
  count.classList.toggle('on', !!active);
  document.body.classList.toggle('filtering', !!active);
  if (active) {
    count.innerHTML = shown
      ? `Показано <b>${shown}</b> ${plural(shown, 'поиск', 'поиска', 'поисков')}`
        + ` в <b>${docs}</b> ${plural(docs, 'документе', 'документах', 'документах')}`
      : 'Ничего не нашлось';
  }
  // Свёрнутая таблица прячет как раз то, что искали, поэтому на время
  // фильтра совпадения раскрываются сами. Что человек открыл руками до
  // фильтра, запоминается и возвращается, когда фильтр снимут.
  document.querySelectorAll('details.searches').forEach(det => {
    if (active) {
      if (det.dataset.was === undefined) det.dataset.was = det.open ? '1' : '';
      det.open = true;
    } else if (det.dataset.was !== undefined) {
      det.open = det.dataset.was === '1';
      delete det.dataset.was;
    }
  });
}
// Набранное в поле подсвечивается там, где его видно: в заголовке,
// номере дела, фамилии, страницах, тексте вердикта. Подсветка — через
// CSS Highlight API, а не обёртку <mark>: текст карточек не меняется, и
// keys() по-прежнему читает заголовок как есть. Браузер без этого API
// просто фильтрует без подсветки. Совпадения ищутся в каждом текстовом
// узле отдельно — слово, разорванное тегами, не подсветится, но
// фамилии и названия в разметке цельные.
function lightUp(q) {
  if (!window.CSS || !CSS.highlights || typeof Highlight === 'undefined') return;
  CSS.highlights.delete('q');
  if (!q) return;
  const hl = new Highlight();
  document.querySelectorAll('.doc, .nil-doc').forEach(d => {
    if (d.style.display === 'none') return;
    const walk = document.createTreeWalker(d, NodeFilter.SHOW_TEXT);
    for (let t = walk.nextNode(); t; t = walk.nextNode()) {
      const p = t.parentElement;
      if (p.closest('[hidden], .hidden')) continue;
      const low = t.data.toLowerCase();
      for (let i = low.indexOf(q); i >= 0; i = low.indexOf(q, i + q.length)) {
        const r = new Range();
        r.setStart(t, i);
        r.setEnd(t, i + q.length);
        hl.add(r);
      }
    }
  });
  if (hl.size) CSS.highlights.set('q', hl);
}
// Фильтр живёт в адресе — ?q=фамилия&s=ok,maybe, — чтобы выборку можно
// было переслать ссылкой и открыть ровно на ней. Пишется replaceState, а
// не pushState: каждая набранная буква иначе стала бы шагом «назад». Якорь
// дела (#bv0000386) при этом остаётся на месте — он живёт в hash, а не в
// параметрах.
function syncURL() {
  const url = new URL(location.href);
  const q = box.value.trim();
  const on = chips.filter(c => c.getAttribute('aria-pressed') === 'true')
                  .map(c => c.dataset.s);
  if (q) url.searchParams.set('q', q); else url.searchParams.delete('q');
  if (on.length) url.searchParams.set('s', on.join(','));
  else url.searchParams.delete('s');
  history.replaceState(null, '', url);
}
function restoreFromURL() {
  const params = new URLSearchParams(location.search);
  const q = params.get('q');
  if (q) box.value = q;
  const s = (params.get('s') || '').split(',').filter(Boolean);
  // Итога, которого в журнале уже нет, среди чипов просто не найдётся —
  // старая ссылка откроется на том, что от её выборки осталось.
  chips.forEach(c => c.setAttribute('aria-pressed',
                                    s.includes(c.dataset.s) ? 'true' : 'false'));
  if (q || s.length) apply();
}
box.addEventListener('input', () => { apply(); syncURL(); });
chips.forEach(c => c.addEventListener('click', () => {
  // Чипы независимы: можно оставить и находки с родством, и находки без
  // него. Повторное нажатие снимает — иначе выбранный по ошибке итог
  // снимался бы только перезагрузкой страницы.
  c.setAttribute('aria-pressed',
                 c.getAttribute('aria-pressed') === 'true' ? 'false' : 'true');
  apply();
  syncURL();
}));
restoreFromURL();

// Ссылка на родословную стоит и в свёрнутой сводке, внутри <summary>:
// без этого клик по имени заодно схлопывал бы таблицу, которую человек
// как раз открыл, чтобы прочесть вердикт.
document.querySelectorAll('summary .person').forEach(a => {
  a.addEventListener('click', e => e.stopPropagation());
});

// Таблицы свёрнуты, и ссылка на соседнее дело приводила бы к закрытой
// карточке: пришли читать вердикт, а видно только заголовок. Поэтому
// дело, на которое указывает якорь, раскрывается само — и при переходе
// по ссылке, и при открытии страницы с готовым #bv0000386 в адресе.
function openTarget() {
  const id = decodeURIComponent(location.hash.slice(1));
  // Дело без находок, чей список ещё не пришёл, на странице пока не
  // существует. Какого оно года, страница не знает, поэтому догружаются
  // все списки, а наведение повторяется, когда они пришли.
  if (id && !document.getElementById(id) && nilsPending()) {
    loadAllNils().then(() => { openTarget(); toAnchor(true); });
    return;
  }
  const sec = id && document.getElementById(id);
  // Дело из свёрнутой части списка: без раскрытия якорю не во что встать.
  const box = sec && sec.classList.contains('more') && sec.closest('.nils.folded');
  if (box) box.querySelector('.nil-more').click();
  const det = sec && sec.querySelector('details.searches');
  if (det) det.open = true;
}
addEventListener('hashchange', openTarget);
openTarget();

// Шапка садится сверху ровно в тот миг, когда её развёрнутый низ доходит
// до края окна: сжатая шапка встаёт на то же место, которое занимал этот
// низ, и подмена не видна — ни скачка, ни всплытия пустой полосы. Место
// уехавшей шапки держит распорка: без неё страница подпрыгнула бы на всю
// её высоту, потому что севшая шапка выпадает из потока.
let top0 = 0, full = 0, compact = 0;

function measure() {
  bar.classList.remove('stuck');
  space.style.height = '0px';
  full = bar.offsetHeight;
  top0 = bar.getBoundingClientRect().top + scrollY;
  // Сжатую высоту меряем ею же самой: она зависит от ширины окна — на
  // телефоне чипы переносятся, счётчики прокручиваются, — и посчитать её
  // заранее нельзя. Между двумя замерами браузер не рисует, так что
  // мигания нет.
  bar.classList.add('stuck');
  compact = bar.offsetHeight;
  bar.classList.remove('stuck');
  document.documentElement.style.setProperty('--stuck-h', compact + 'px');
  sync(true);
}

function sync(force) {
  const on = scrollY > top0 + full - compact;
  if (!force && on === bar.classList.contains('stuck')) return;
  bar.classList.toggle('stuck', on);
  space.style.height = on ? full + 'px' : '0px';
}

// Окно с вырезкой. Вырезка мелкая — сотня пикселей в высоту, — и в строке
// журнала она годится, чтобы узнать слово, но не чтобы читать буквы. Здесь
// она открывается во весь экран и тянется дальше кнопками: спор о том, «ъ»
// там или «ь», решается только увеличением.
//
// Открывается окно, впрочем, страницей, а не вырезкой: вырезка отвечает,
// нашлась ли фамилия, а страница — где она стоит, в алфавитном списке или
// в объявлении о торгах. Найденное слово обведено рамкой по координатам из
// boxes.json, остальное притушено. Страница — файл рядом с журналом, и
// пока она грузится, в окне стоит вырезка, вшитая в страницу; она же
// остаётся насовсем, если файла рядом не оказалось.
const lb = document.getElementById('lb');
const lbimg = document.getElementById('lbimg');
const stage = document.getElementById('lbstage');
const zlabel = document.getElementById('lbzoom');
const frame = document.getElementById('lbframe');
const pagebtn = document.getElementById('lbpage');
const fulllink = document.getElementById('lbfull');
const caption = document.getElementById('lbtitle');
// Свои размеры картинки берём у превью: оно уже нарисовано, а у картинки в
// окне naturalWidth появляется только после загрузки — считать по нему
// значило бы мерить нули. Они же и мерка увеличения: 100% — это вырезка
// такой, какой она стоит в строке, независимо от того, сколько пикселей
// в самом скане.
let nw = 1, nh = 1, zoom = 1, want = 0;
// С чего окно открыли и что в нём сейчас: вырезка или целая страница.
let shot = null, whole = false;

function setZoom(z) {
  const pw = lbimg.offsetWidth || 1, ph = lbimg.offsetHeight || 1;
  // Что было в середине окна, там и остаётся: без пересчёта прокрутки
  // увеличение уводило бы вырезку в левый верхний угол.
  const cx = (stage.scrollLeft + stage.clientWidth / 2) / pw;
  const cy = (stage.scrollTop + stage.clientHeight / 2) / ph;
  // Нижний порог у вырезки и у страницы разный. Вырезке меньше половины
  // натуральной величины незачем — она и так мельче окна; страницу же
  // «по окну» ужимает впятеро, и порог в половину не давал вписать её
  // целиком, останавливая ровно на 50% и обрезая лист по краям.
  zoom = Math.min(16, Math.max(whole ? .05 : .5, z));
  lbimg.style.width = Math.round(nw * zoom) + 'px';
  zlabel.textContent = Math.round(zoom * 100) + '%';
  stage.scrollLeft = cx * lbimg.offsetWidth - stage.clientWidth / 2;
  stage.scrollTop = cy * lbimg.offsetHeight - stage.clientHeight / 2;
}

// «По окну» значит разное для вырезки и для страницы. Вырезка меньше окна
// во все стороны, и показать её один к одному значило бы открыть окно ради
// той же марки, что стояла в строке: её тянем вверх, но не выше
// восьмикратной — дальше растёт не буква, а зерно скана. Страницу, наоборот,
// вписываем целиком: за этим её и просят.
function fit() {
  const w = (stage.clientWidth - 44) / nw, h = (stage.clientHeight - 44) / nh;
  setZoom(whole ? Math.min(w, h) : Math.max(1, Math.min(w, h, 8)));
  stage.scrollLeft = (stage.scrollWidth - stage.clientWidth) / 2;
  stage.scrollTop = (stage.scrollHeight - stage.clientHeight) / 2;
}


function showCrop() {
  const img = shot.querySelector('img');
  whole = false;
  frame.hidden = true;
  nw = img.naturalWidth || img.offsetWidth || 1;
  nh = img.naturalHeight || img.offsetHeight || 1;
  lbimg.src = img.src;
  lbimg.alt = img.alt;
  caption.textContent = img.alt;
  fulllink.href = shot.dataset.full;
  fulllink.title = 'Открыть файл вырезки';
  pagebtn.textContent = 'страница целиком';
  fit();
  // В страницу вырезка вшита ужатой до 620 px — в скане их две тысячи, и
  // вшивать столько восемьдесят раз значило бы вчетверо утяжелить журнал
  // ради картинок, которые почти всегда просто пролистывают. Поэтому окно,
  // открывшись, подменяет превью файлом из crops/: место и размер те же,
  // резкость — скана. Журнал, унесённый от своих папок, файла не найдёт и
  // останется с превью — так же, как ссылка «полный размер».
  const mine = ++want;
  const hi = new Image();
  hi.onload = () => { if (mine === want) lbimg.src = hi.src; };
  hi.src = shot.dataset.full;
}

function showWhole() {
  const b = shot.dataset.box.split(',').map(Number);
  const sz = shot.dataset.size.split(',').map(Number);
  const mine = ++want;
  const hi = new Image();
  // Страница лежит файлом рядом с журналом, а не внутри него. Не нашлась —
  // значит журнал унесли от папок или страницу вычистил prune.py. Тогда
  // остаёмся с вырезкой и убираем переключатель: кнопка, которая ничего не
  // открывает, хуже, чем её отсутствие.
  hi.onerror = () => {
    if (mine !== want) return;
    shot.removeAttribute('data-page');
    pagebtn.hidden = true;
    showCrop();
  };
  hi.onload = () => {
    if (mine !== want) return;
    whole = true;
    nw = sz[0];
    nh = sz[1];
    lbimg.src = hi.src;
    // Рамка ставится в долях от картинки, поэтому увеличение её не
    // касается: доли те же и при 50%, и при 600%.
    frame.style.left = 100 * b[0] / nw + '%';
    frame.style.top = 100 * b[1] / nh + '%';
    frame.style.width = 100 * (b[2] - b[0]) / nw + '%';
    frame.style.height = 100 * (b[3] - b[1]) / nh + '%';
    frame.hidden = false;
    caption.textContent = lbimg.alt + ' · страница целиком';
    fulllink.href = shot.dataset.page;
    fulllink.title = 'Открыть файл страницы';
    pagebtn.textContent = 'одна вырезка';
    // Страница открывается вписанной в окно, а не наведённой на слово:
    // за ней идут ради того, что находку окружает, и первым делом
    // смотрят, что это за лист вообще — список, приказ или объявление.
    // Искать на нём слово глазами не приходится и при таком уменьшении:
    // рамка — единственное непритушенное место на листе.
    fit();
  };
  hi.src = shot.dataset.page;
}

// Превью лежит файлом рядом с журналом, а не внутри него. Файла нет —
// значит журнал унесли от папок или вырезку вычистили. Тогда вместо
// битой картинки остаётся подпись, и она называет недостающий файл:
// «картинка не загрузилась» человеку ничего не говорит, имя файла —
// говорит, где её искать.
document.querySelectorAll('.crop .shot img').forEach(img => {
  img.addEventListener('error', () => {
    const box = img.closest('.crop');
    box.classList.add('gone');
    box.querySelector('.cap').textContent =
      'вырезка — файл ' + box.querySelector('.shot').dataset.full
      + ', рядом с журналом его нет';
  });
});

document.querySelectorAll('.crop .shot').forEach(btn => {
  btn.addEventListener('click', () => {
    shot = btn;
    pagebtn.hidden = !btn.dataset.page;
    lb.showModal();
    showCrop();   // размеры окна известны только после showModal
    if (btn.dataset.page) showWhole();
  });
});

pagebtn.addEventListener('click', () => whole ? showCrop() : showWhole());

document.getElementById('lbin').addEventListener('click', () => setZoom(zoom * 1.5));
document.getElementById('lbout').addEventListener('click', () => setZoom(zoom / 1.5));
document.getElementById('lbfit').addEventListener('click', fit);
document.getElementById('lbclose').addEventListener('click', () => lb.close());
// Щелчок мимо окна закрывает: цель события — сам <dialog> только тогда,
// когда попали в поле вокруг него.
lb.addEventListener('click', e => { if (e.target === lb) lb.close(); });
lb.addEventListener('keydown', e => {
  const k = e.key;
  if (k === '+' || k === '=') setZoom(zoom * 1.5);
  else if (k === '-' || k === '_') setZoom(zoom / 1.5);
  else if (k === '0') fit();
  // Переключатель есть и на клавише: страницу с вырезкой сличают туда-сюда,
  // и каждый раз целиться в кнопку — лишнее движение.
  else if ((k === 'п' || k === 'p') && !pagebtn.hidden)
    whole ? showCrop() : showWhole();
  else return;
  e.preventDefault();
});
// Колесо само по себе мотает увеличенную вырезку — это его обычная работа.
// Увеличивает щипок трекпада, который браузер шлёт как колесо с ctrl.
stage.addEventListener('wheel', e => {
  if (!e.ctrlKey && !e.metaKey) return;
  e.preventDefault();
  setZoom(zoom * (e.deltaY < 0 ? 1.12 : 1 / 1.12));
}, {passive: false});
// Тянуть мышью: полосы прокрутки для картинки — неудобная мелочь. Палец не
// трогаем: сенсорный экран мотает содержимое сам, и вторая, своя прокрутка
// поверх его собственной уводила бы вырезку вдвое быстрее пальца.
let drag = null;
stage.addEventListener('pointerdown', e => {
  if (e.button || e.pointerType !== 'mouse') return;
  drag = {x: e.clientX, y: e.clientY, l: stage.scrollLeft, t: stage.scrollTop};
  stage.setPointerCapture(e.pointerId);
  stage.classList.add('grab');
});
stage.addEventListener('pointermove', e => {
  if (!drag) return;
  stage.scrollLeft = drag.l - (e.clientX - drag.x);
  stage.scrollTop = drag.t - (e.clientY - drag.y);
});
['pointerup', 'pointercancel'].forEach(t => stage.addEventListener(t, () => {
  drag = null;
  stage.classList.remove('grab');
}));

addEventListener('scroll', () => sync(), {passive: true});
addEventListener('resize', () => { measure(); if (lb.open) fit(); });
// Знак нарисован в самой странице, но кегли считает шрифт: до его загрузки
// высота шапки не окончательная, и порог оказался бы на десяток пикселей
// не там.
addEventListener('load', measure);
measure();

// Якорь в адресе — это просьба показать дело или год, и при перезагрузке
// тоже. Сам браузер при перезагрузке якорь не слушает: он возвращает
// прокрутку, какая была, и страница открывалась где-то посередине, мимо
// дела из адреса. Поэтому восстановление снято — но только когда якорю
// есть куда вести, иначе перезагрузка без якоря бросала бы читающего
// наверх.
function anchorTarget() {
  const id = decodeURIComponent(location.hash.slice(1));
  return id ? document.getElementById(id) : null;
}
if (anchorTarget() && 'scrollRestoration' in history) {
  history.scrollRestoration = 'manual';
}
// Прокрутка дважды: сразу — чтобы не мелькнул верх страницы, и на load —
// когда догрузился шрифт и шапка перемерена, иначе дело съехало бы на её
// разницу. Если человек успел прокрутить сам, второй раз его не дёргаем.
// Флаг сбрасывается каждым наведением: прокрутил человек до перехода по
// ссылке — это не повод бросать доводку после него.
let moved = false;
['wheel', 'touchstart', 'keydown'].forEach(t =>
  addEventListener(t, () => { moved = true; }, {passive: true}));
function toAnchor(settle) {
  const el = anchorTarget();
  if (!el) return;
  moved = false;
  el.scrollIntoView();
  if (!settle) return;
  // Высота дел за экраном — оценка (content-visibility в стилях), и чем
  // ниже цель, тем сильнее прокрутка по оценке промахивается. Хуже того,
  // промах вылезает уже после наведения: дойдя до соседних дел, браузер
  // верстает их по-настоящему, и цель уезжает из-под глаз. Поэтому
  // наводимся не один раз, а пока она не перестанет двигаться — но не
  // дольше двух десятков кадров и только пока человек не тронул страницу
  // сам: дальше это уже не наведение, а борьба с читающим.
  let left = 24, at = el.getBoundingClientRect().top;
  const again = () => {
    if (moved || !left--) return;
    const now = el.getBoundingClientRect().top;
    if (Math.abs(now - at) > 1) {
      el.scrollIntoView();
      at = el.getBoundingClientRect().top;
    }
    requestAnimationFrame(again);
  };
  requestAnimationFrame(again);
}
toAnchor(true);
addEventListener('load', () => { if (!moved) toAnchor(true); });
// Переход по ссылке внутри страницы — пузырь года, ссылка между делами —
// промахивается так же: под фильтром найденные карточки раскрыты, и
// настоящая высота дел выше цели во много раз больше оценки свёрнутой.
// Браузер прыгает по оценке, поэтому после его прыжка наводимся сами.
// Ссылка на якорь, который уже в адресе, hashchange не даёт — её ловим
// кликом, после того как браузер сделал свой прыжок.
addEventListener('hashchange', () => toAnchor(true));
document.addEventListener('click', e => {
  const a = e.target.closest('a[href^="#"]');
  if (a && a.hash === location.hash) setTimeout(() => toAnchor(true));
});

// Наверх — и якорь из адреса долой: иначе перезагрузка унесла бы обратно к
// делу, от которого только что ушли. Фильтр в параметрах остаётся.
document.getElementById('totop').addEventListener('click', () => {
  if (location.hash) {
    history.replaceState(null, '', location.pathname + location.search);
  }
  scrollTo({top: 0, behavior: 'smooth'});
});
"""


def _saved_icon() -> str:
    """Сохранённая иконка как data: URI для автономного journal.html."""
    data = (ROOT / "favicon.ico").read_bytes()
    return "data:image/x-icon;base64," + base64.b64encode(data).decode()


def _favicon() -> str:
    """Ять на тёмном поле для вкладки браузера."""
    return _saved_icon()


def _mark() -> str:
    """Та же сохранённая иконка для знака в заголовке."""
    return _saved_icon()


def e(s):
    return html.escape(str(s), quote=True)


def plural(n, one, few, many):
    """Русское склонение при числительном: 1 поиск, 2 поиска, 5 поисков."""
    if 11 <= n % 100 <= 14:
        return many
    d = n % 10
    return one if d == 1 else few if 2 <= d <= 4 else many


# --- разметка вердикта -------------------------------------------------
#
# Вердикт вычитывается глазами и потому длинный: цитата из приказа, разбор
# отклонённых кандидатов, оговорка о полноте. Сплошным абзацем всё это
# читается плохо, а главное — цитата из документа неотличима от моего
# пересказа. Разметка ставится здесь, при сборке страницы, а не хранится
# в searches.jsonl: источник истины остаётся простым текстом, и правило
# задним числом приводит в порядок все вердикты, включая записанные
# годы назад.
#
# Курсив — цитаты: «…» это выписка из приказа, '…' — распознанная форма
# слова. Жирный — то, что автор вердикта уже выделил капслоком: сам итог
# («НЕ НАЙДЕНА»), имя человека в разборе, оговорки вроде «СТАНИЦА НЕ
# НАЗВАНА». Своей эмфазы журнал не придумывает.

# Апострофы в вердиктах ставятся парами, и пары считаются слева направо,
# поэтому длину цитаты ограничивать не нужно — а нельзя: потолок в 80
# знаков пропускал длинную выписку (bv0000407, стр. 494) и спаривал её
# закрывающий апостроф со следующим открывающим, так что курсивом
# оказывалась не цитата, а мой текст между двумя цитатами.
# Вердикты постоянно ссылаются на соседние тома: «ТОТ ЖЕ ЧЕЛОВЕК, что в
# bv0000386 (1873, стр. 208)». В журнале все дела лежат на одной странице,
# так что такой номер — готовая ссылка на якорь соседней карточки, и
# читать цепочку находок можно не листая глазами.
# Газетный `pn` сюда попал не сразу, и полгода ссылки между выпусками
# оставались простым текстом: подшивка ссылается сама на себя чаще любых
# книг — объявление печатается трижды, список присяжных продолжается из
# номера в номер, — и как раз эти цепочки читателю и нужны.
DOC_ID = re.compile(r"\b%s\b" % docstore.DOC_ID.pattern)

QUOTE = re.compile(r"«[^»]*»|'[^']*'")

# Капслоком набирается только кириллица: латинские CAPS в вердиктах —
# это OCR и bv-номера, выделять их незачем. Дореформенные прописные
# входят в набор: без них «АЛЕКСѢЙ МОГУЧЕВЪ» разваливается надвое, и
# ять посередине остаётся невыделенным.
CAP = "А-ЯЁІѢѲѴ"
CAPS = re.compile(rf"[{CAP}]{{2,}}(?:[ \u00a0-]+[{CAP}]+)*")

# Абзац начинается с номера разбираемого человека — «(1)», «(2)» —
# или с капслочной врезки. Кроме них у вердиктов есть устойчивые зачины
# проверочной части: с них начинается не новая мысль, а новый раздел.
BREAK = re.compile(
    rf"(?<=[.!?])\s+(?=\(\d\)\s|[{CAP}]{{2,}}(?:[ \u00a0-]+[{CAP}]+)+[ ,.:—]"
    rf"|[{CAP}]{{2,}}(?:[ \u00a0-]+[{CAP}]+)*:"
    r"|Отклонен|Проверочные поиски|Режим --short|Сверены все|Счёт по)")


# Первое упоминание этих мест в вердикте становится ссылкой на страницу
# family.sacret.ru — остальные вхождения того же места в том же вердикте
# остаются простым текстом, повторная ссылка на абзац ничего не добавляет.
# Формы — только падежи самого места, не производные прилагательные
# («ростовские» Кармазины остаются текстом, а не Ростовом).
#
# У большинства томов старая орфография — и первое (иногда единственное)
# упоминание места может стоять внутри цитаты дореформенным письмом, где
# «е» в окончании — это «ять» ([[verdict-orthography]] цитаты разрешает).
# Твёрдый знак сам по себе не мешает: он и в современном алфавите входит
# в диапазон а-я, а вот «ять» в этот диапазон не входит — суффиксные
# классы ниже её учитывают отдельно.
PLACE_LINKS = [
    (re.compile(r"\b(?:Кочетовская|Кочетовской|Кочетовскую)\b", re.I),
     "https://family.sacret.ru/places/p0013/"),
    (re.compile(r"\b(?:Новочеркасск|Новочеркасска|Новочеркасску"
                r"|Новочеркасске|Новочеркасскѣ)\b", re.I),
     "https://family.sacret.ru/places/p0000/"),
    (re.compile(r"\bвоенно-ремесленн[а-яѣі]+\s+школ[а-яѣі]*\b", re.I),
     "https://family.sacret.ru/places/p0043/"),
    (re.compile(r"\bвоенно-фельдшерск[а-яѣі]+\s+школ[а-яѣі]*\b", re.I),
     "https://family.sacret.ru/places/p0044/"),
    (re.compile(r"\b(?:Ровеньки|Ровеньков|Ровенькам|Ровеньках|Ровеньками)\b", re.I),
     "https://family.sacret.ru/places/p0027/"),
    (re.compile(r"\b(?:Ростов-на-Дону|Ростова-на-Дону|Ростове-на-Дону|Ростовѣ-на-Дону"
                r"|Ростову-на-Дону"
                r"|Ростов|Ростова|Ростову|Ростовом|Ростовомъ|Ростове|Ростовѣ)\b", re.I),
     "https://family.sacret.ru/places/p0007/"),
    (re.compile(r"\b(?:Санкт-Петербург|Санкт-Петербурга|Санкт-Петербургу"
                r"|Санкт-Петербургом|Санкт-Петербургомъ|Санкт-Петербурге|Санкт-Петербургѣ)\b",
                re.I),
     "https://family.sacret.ru/places/p0012/"),
    (re.compile(r"\b(?:Москва|Москвы|Москве|Москвѣ|Москву|Москвой|Москвою)\b", re.I),
     "https://family.sacret.ru/places/p0023/"),
]

# Плейсхолдер ставится до экранирования и разбора цитат/капслока, чтобы
# само место могло встретиться внутри «ёлочек» или капслочной врезки —
# и переживает оба прохода: символ вне кириллицы и вне ASCII-разметки,
# ни QUOTE, ни CAPS, ни html.escape его не трогают.
PLACE_MARK = ""


def place_links(text):
    """Первое упоминание каждого места из PLACE_LINKS -> плейсхолдер."""
    marks = {}

    def sub(url):
        def _sub(m):
            token = f"{PLACE_MARK}{len(marks)}{PLACE_MARK}"
            marks[token] = (m.group(), url)
            return token
        return _sub

    for pattern, url in PLACE_LINKS:
        text = pattern.sub(sub(url), text, count=1)
    return text, marks


def markup(text: str, known=(), skip=None) -> str:
    """Текст вердикта -> HTML: цитаты курсивом, капслок жирным, абзацы.

    `known` — дела, которые есть на этой же странице: только их номера
    становятся ссылками. Ссылка на якорь, которого нет, ведёт в никуда
    и молча: лучше оставить номер текстом. `skip` — само это дело, на
    себя ссылаться незачем.
    """
    text, place_marks = place_links(text)

    def link(s):
        """s уже экранирован: подставляем якоря в готовый HTML."""
        return DOC_ID.sub(
            lambda m: (f"<a class=doclink href='#{m.group()}'>{m.group()}</a>"
                       if m.group() in known and m.group() != skip
                       else m.group()), s)

    def inline(s):
        out, pos = [], 0
        for m in QUOTE.finditer(s):
            out.append(caps(s[pos:m.start()]))
            # Кавычки-ёлочки — часть цитаты и остаются, а прямые апострофы
            # были в тексте заменой курсиву: раз курсив теперь настоящий,
            # они только сорят.
            q = m.group()
            q = q[1:-1] if q[0] == "'" else q
            out.append(f"<em>{link(e(q))}</em>")
            pos = m.end()
        out.append(caps(s[pos:]))
        return "".join(out)

    def caps(s):
        out, pos = [], 0
        for m in CAPS.finditer(s):
            out.append(link(e(s[pos:m.start()])))
            out.append(f"<strong>{e(m.group())}</strong>")
            pos = m.end()
        out.append(link(e(s[pos:])))
        return "".join(out)

    out = "".join(f"<p>{inline(p.strip())}</p>"
                  for p in BREAK.split(text.strip()) if p.strip())
    for token, (name, url) in place_marks.items():
        out = out.replace(
            token,
            f"<a class=place href='{url}' target=_blank>{e(name)}</a>")
    return out


def _page_key(p):
    """Номера страниц идут по-числовому: '99' раньше '104', а не наоборот."""
    return (0, int(p)) if str(p).isdigit() else (1, 0, str(p))


def confirmed_pages(r):
    """Страницы находки и подмножество тех, где родство установлено.

    Для старых вердиктов, записанных без поля `confirmed`, номера всё ещё
    разбираются из текста — он врёт, но реже, чем пустота на месте находки.
    Поля `kin` у них нет вовсе, и такая находка честно показывается как
    «родство не установлено»: молчание — не подтверждение.
    """
    if r["status"] != "found":
        return set(), set()
    conf = set(r.get("confirmed")
               or re.findall(r"стр\.?\s*(\d+)", r.get("verdict", ""), re.I))
    kin = set(r.get("kin") or []) & conf
    return conf, kin


def row_badge(r):
    """Подпись и цвет итога. Находка расщепляется по установленному родству."""
    label, cls = STATUS[r["status"]]
    if r["status"] != "found":
        return label, cls
    _, kin = confirmed_pages(r)
    return (KIN_LABEL, "ok") if kin else (MAYBE_LABEL, "maybe")


def kin_people(r, ident=None):
    """Кто найден: записи реестра для страниц с подтверждённым родством.

    Порядок — по номеру страницы, повторы убраны: один человек, найденный
    на трёх страницах тома, называется один раз. Неизвестный
    идентификатор молча пропускается — реестр правится руками, и
    опечатка в нём не должна ронять сборку журнала.
    """
    known = roster()
    _, kin = confirmed_pages(r)
    by_page = r.get("persons") or {}
    out = OrderedDict()
    for page in sorted(kin, key=int):
        pid = by_page.get(page)
        if pid in known:
            out[pid] = known[pid]
        # Второй участник того же события (жена-совладелица в одних торгах)
        # назван в вердикте, но флаг --person держит одного человека на
        # страницу — без этого его страница в родословной осталась бы
        # без ссылки.
        for other in co_participants().get((ident, page, pid), ()):
            if other in known:
                out.setdefault(other, known[other])
    return out


@functools.lru_cache(maxsize=1)
def co_participants():
    """{(документ, страница, человек): [другие участники]} из events.jsonl."""
    out = {}
    for ev in events.read_events():
        if ev.get("others") and ev.get("document"):
            key = (ev["document"], str(ev.get("page")), ev.get("person"))
            out.setdefault(key, []).extend(ev["others"])
    return out


def person_link(pid, who):
    title = " · ".join(x for x in (who.get("годы"), who.get("кто")) if x)
    return (f"<a class=person href='{e(who.get('url', ''))}' target=_blank "
            f"title='{e(title)}'>{e(who.get('имя', pid))}</a>")


def person_links(r, ident=None):
    return "".join(person_link(pid, who) for pid, who in kin_people(r, ident).items())


def crops_for(ident, surname, pages):
    """Вырезки подтверждённых находок: <документ>/crops/pNNNN_основа_N.png.

    Только страницы, названные в вердикте: в crops/ лежат и отсеявшиеся
    кандидаты, а показывать их рядом со словом «найдена» — значит выдавать
    посторонние слова за находку.
    """
    try:
        from surnamefind.search import stem_query
        stem, _ = stem_query(surname)   # второе — позиции дореформенных литер
    except Exception:
        return []
    d = docstore.doc_dir(ident) / "crops"
    if not d.exists():
        return []
    out = []
    for page in sorted(pages, key=int):
        for f in sorted(d.glob(f"p{int(page):04d}_{stem}_*.png")):
            out.append((int(page), f))
    return out


def group_by_page(crops):
    """Вырезки одной страницы — вместе, в порядке, который дал crops_for.

    Подпись про родство и имя человека журнал знает по **странице**:
    `--kin` и `--person` называют страницу, а не место на ней. Пока
    вырезка одна, это одно и то же, и подпись можно ставить под
    картинкой. Когда их несколько, повторённая под каждой подпись
    объявляет всех однофамильцев одним человеком — а именно так и
    вышло на стр. 35 выпуска pn0024233, где рядом стоят Филипп
    Петрович Кармазин, его сын Анисим и посторонний Василий Демьянов:
    все три вырезки были подписаны именем Филиппа Петровича.

    Поэтому подпись поднимается над группой и произносится один раз,
    а сами вырезки идут без имён. Разбор, кто из них кто, остаётся
    в вердикте — там он и был всё это время.
    """
    out = OrderedDict()
    for page, f in crops:
        out.setdefault(page, []).append(f)
    return list(out.items())


def shot_page(ident: str, f: pathlib.Path):
    """Страница, с которой снята вырезка, и место вырезки на ней.

    Вырезка отвечает на вопрос «нашлась ли фамилия», страница — на
    вопрос «где она стоит»: в алфавитном списке, в приказе или в
    объявлении о торгах. Второй вопрос задают сразу после первого, и до
    сих пор на него отвечали, открывая скан руками.

    Координаты лежат в `crops/boxes.json` (см. boxes.py), но одних их
    мало: скан — это мегабайт рядом с журналом, а не внутри него, и
    prune.py оставляет на диске только страницы подтверждённых находок.
    Нет файла — нет и предложения его открыть.
    """
    info = boxes.load(ident).get(f.name)
    if not info:
        return None
    page = docstore.doc_dir(ident) / "scans" / f"p{int(info['page']):04d}.jpg"
    if not page.exists():
        return None
    return page.relative_to(ROOT), info["box"], info["size"]


def thumb_html(f: pathlib.Path, surname: str, page: int) -> str:
    """Картинка вырезки: превью, если оно сделалось, иначе сама вырезка.

    Вырезка на месте превью тяжелее его в десятки раз — четыреста
    килобайт против двадцати, — но грузится всё так же по подходу и
    только своей строкой. Пустое место вместо находки хуже.
    """
    alt = f"{e(surname)}, стр. {page}"
    thumb = thumb_file(f)
    if thumb:
        src, w, h = thumb
        size = f" width={w} height={h}"
    else:
        src, size = f.relative_to(ROOT), ""
    return (f"<img alt='{alt}' src='{e(str(src))}'{size} "
            f"loading=lazy decoding=async>")


def shot_html(ident: str, surname: str, page: int, f: pathlib.Path) -> str:
    """Вырезка в строке журнала: картинка-кнопка и подпись под ней."""
    place = shot_page(ident, f)
    crop = e(str(f.relative_to(ROOT)))
    if place:
        src, box, size = place
        where = (f" data-page='{e(str(src))}'"
                 f" data-box='{','.join(str(int(v)) for v in box)}'"
                 f" data-size='{','.join(str(int(v)) for v in size)}'")
        title = "Открыть страницу целиком, с выделенным словом"
        cap = (f"вырезка из скана, <a href='{e(str(src))}'>страница целиком</a>"
               f", <a href='{crop}'>полный размер</a>")
    else:
        where, title = "", "Открыть вырезку крупно"
        cap = f"вырезка из скана, <a href='{crop}'>полный размер</a>"
    return (f"<div class=crop>"
            f"<button class=shot type=button title='{title}' "
            f"data-full='{crop}'{where}>"
            f"{thumb_html(f, surname, page)}"
            f"</button>"
            f"<div class=cap>{cap}</div></div>")


# Превью вырезки — файл рядом с журналом, а не data:URI внутри него.
# Вшитыми картинками журнал весил 4.2 МБ, и 3.1 из них (73%) — девяносто
# две вырезки в base64. Тянулись они все разом, включая те, до которых
# читающий никогда не долистает: половина находок лежит в свёрнутых
# таблицах, а половина — в годах, куда никто не заходил. Файл браузер
# берёт по мере подхода (`loading=lazy`), и три мегабайта превращаются в
# десяток килобайт на ту вырезку, что попала на экран.
#
# Цена — журнал, унесённый от своих папок, останется без превью. Вполне
# автономным он и не был: «полный размер» и «страница целиком» всегда
# лежали файлами рядом, и лайтбокс на месте подменяет превью файлом из
# crops/. Теперь от папок зависит и первая картинка — зато остальные
# девять десятых веса не грузятся вовсе.
THUMBS = "thumbs"


def thumb_file(path: pathlib.Path, max_w=620):
    """Превью вырезки: `<документ>/crops/thumbs/<то же имя>`, 620 px.

    Возвращает (путь от корня, ширина, высота) или None, если превью не
    сделать. Подкаталог, а не соседний файл в crops/: по соседству его
    подобрали бы чужие обходы — `crops_for` ищет вырезки шаблоном
    `pNNNN_основа_*.png`, и превью попало бы в журнал второй картинкой.

    Файл пишется на сборке и коммитится вместе с вырезкой: Pages
    выкладывает рядом с журналом ровно то, на что журнал ссылается, и
    список этот собирает из самого journal.html.

    Готовое превью не переделывается, пока вырезка его не новее: журнал
    пересобирается после каждого поиска, а девяносто картинок ужимаются
    дольше, чем собирается вся остальная страница.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    dst = path.parent / THUMBS / path.name
    try:
        if dst.exists() and dst.stat().st_mtime >= path.stat().st_mtime:
            with Image.open(dst) as ready:
                return dst.relative_to(ROOT), ready.width, ready.height
        with Image.open(path) as src:
            im = src
            if im.width > max_w:
                im = im.resize((max_w, round(im.height * max_w / im.width)),
                               Image.LANCZOS)
            im = im.convert("L")
            dst.parent.mkdir(parents=True, exist_ok=True)
            im.save(dst, "PNG", optimize=True)
            return dst.relative_to(ROOT), im.width, im.height
    except Exception:
        return None


# Чем меньше, тем важнее показать: за год могло быть два дела, и полоса
# должна назвать лучший исход, а не последний по алфавиту.
RANK = {"ok": 0, "maybe": 1, "wait": 2, "todo": 2, "no": 3, "gap": 4}


def year_anchor(y: int) -> str:
    """Имя якоря года. Отдельное от имён дел: `bv0000407` — это дело, а
    `g1897` — год, и по году может лежать не одно дело."""
    return f"g{y}"


# Дела без года стоят в конце списка, и до них полоса не доводит: ряд
# кончается последним известным годом. Пузырь в хвосте полосы — их
# единственная ссылка, а якорь у него отдельный: года у такого дела нет,
# и `g...` для него не построить.
NOYEAR_ANCHOR = "no-year"


def year_strip(docs) -> str:
    """Сплошной ряд лет от первого до последнего: где документ, где пробел.

    Клетка ведёт на год, а не на дело. Пока журнал состоял из одних
    приказов, год и дело были одним и тем же, и клетка вела прямо на
    `bv...`. С адрес-календарями год перестаёт быть уникальным: «Приказы
    за 1899» и «Памятная книжка на 1899» — разные дела одного года, и
    ссылка на дело увела бы мимо половины года. Цвет при этом берётся по
    лучшему исходу за год: если родственник найден хоть в одной книге,
    год зелёный.
    """
    years, counts = {}, {}
    noyear, noyear_cls = 0, None
    for ident, d in docs.items():
        st = {r["status"] for r in d["rows"]}
        kin = any(confirmed_pages(r)[1] for r in d["rows"])
        cls = ("ok" if kin else
               "maybe" if "found" in st else
               "wait" if (not st or st & {"unclear", "pending"}) else "no")
        y = d.get("year")
        if y is None:
            # Год не проставлен: либо книга о нём молчит (альманах,
            # справочник), либо он есть, но полосу рвёт — «Донские дела»
            # издают документы 1648-1654 годов, и один такой том растянул
            # бы ряд на два с половиной века пустых клеток. Цвет считается
            # так же, как у года с двумя делами: по лучшему исходу.
            noyear += 1
            if RANK.get(cls, 9) < RANK.get(noyear_cls, 9):
                noyear_cls = cls
            continue
        counts[y] = counts.get(y, 0) + 1
        # Два дела за один год — берём лучший исход: год всё равно проверен.
        if RANK.get(cls, 9) < RANK.get(years.get(y, "gap"), 9):
            years[y] = cls
    if not years:
        return ""
    lo, hi = min(years), max(years)
    cells = []
    for y in range(lo, hi + 1):
        if y in years:
            n = counts[y]
            title = (f" title='{n} {plural(n, 'дело', 'дела', 'дел')} "
                     f"за этот год'" if n > 1 else "")
            cells.append(f"<a class='year {years[y]}' "
                         f"href='#{year_anchor(y)}'{title}>{y}"
                         + (f"<i class=more>{n}</i>" if n > 1 else "")
                         + "</a>")
        else:
            cells.append(f"<span class='year gap' title='не смотрели'>{y}</span>")
    if noyear:
        cells.append(
            f"<a class='year noyear {noyear_cls}' href='#{NOYEAR_ANCHOR}' "
            f"title='{noyear} {plural(noyear, 'дело', 'дела', 'дел')} "
            "без года: том, который в полосу лет не встаёт'>без года"
            + (f"<i class=more>{noyear}</i>" if noyear > 1 else "") + "</a>")
    seen, gaps = sum(counts.values()), (hi - lo + 1) - len(years)
    # Счёт полосы меньше общего числа дел ровно на дела без года, и глаз
    # об это спотыкается: вверху 550, здесь 542. Называем оба числа сразу,
    # чтобы разницу не пришлось выводить самому. Склоняется при этом
    # последнее числительное — «542 из 550 дел», но «542 дела», когда дел
    # без года нет и второго числа не появляется.
    total = seen + noyear
    of_all = f" из {total}" if noyear else ""
    cases = plural(total, 'дело', 'дела', 'дел')
    note = (f"{lo}—{hi}: просмотрено {seen}{of_all} {cases} за {len(years)} "
            f"{plural(len(years), 'год', 'года', 'лет')}, "
            f"{gaps} {plural(gaps, 'год', 'года', 'лет')} в промежутке "
            "не открывали." if gaps else
            f"{lo}—{hi}: сплошь, без пробелов, {seen}{of_all} {cases}.")
    # Дела без года в счёт полосы не входят: она про годы, а у них его нет.
    # Но и потеряться они не должны, поэтому названы отдельно — сразу за
    # числом «542 из 550», разницу в котором эта строка и объясняет.
    multi = (f" Ещё {noyear} {plural(noyear, 'дело', 'дела', 'дел')} "
             "без года — они в конце списка." if noyear else "")
    if any(n > 1 for n in counts.values()):
        multi += (" Цифра в клетке — сколько дел за этот год; цвет по "
                  "лучшему из них.")
    return ("<div class=years>" + "".join(cells) + "</div>"
            f"<p class=years-note>{note}{multi} Зелёный — найден человек, чьё "
            "родство установлено; синий — фамилия найдена, но это "
            "однофамилец или родство не доказано; серый — искали и не "
            "нашли, пунктир — дело не смотрели.</p>")


def coverage(ident):
    """Насколько распознаванию этого документа можно верить.

    Отрицательный результат ("фамилия не встречается") имеет силу только
    там, где текст читаем. Без этой строки журнал обещает больше, чем
    обосновано: 29% страниц bv0000386 Tesseract читает плохо, и именно
    на такой странице был пропущен "Могучевъ".
    """
    import json as _json
    d = docstore.doc_dir(ident)
    qf = d / "quality.json"
    if not qf.exists():
        return None
    q = _json.loads(qf.read_text(encoding="utf-8"))
    weak = set(q.get("weak", []))
    bands = d / "ocr_bands"
    rescued = {int(f.stem[1:]) for f in bands.glob("p*.txt")} if bands.exists() else set()
    return {"total": len(q.get("pages", {})), "weak": len(weak),
            "rescued": len(weak & rescued)}


def readability(cov):
    """Доля надёжно распознанных страниц и цвет её бейджа; None — не мерили."""
    if not cov or not cov["total"]:
        return None
    pct = (cov["total"] - cov["weak"]) / cov["total"]
    return pct, ("ok" if pct >= 0.85 else "wait" if pct >= 0.6 else "no")


# Дела, где по всем фамилиям «не найдена», печатаются строкой списка, а не
# карточкой. Таких в журнале подавляющее большинство — 658 из 716 к
# сентябрю 2026-го, — и карточки с одинаковым серым итогом хоронили под
# собой те немногие, где что-то нашлось. Свёртка — только представление:
# collect() собирает для них всё то же, и вернуть карточки — поставить False.
COMPACT_ABSENT = True


def all_absent(d) -> bool:
    return bool(d["rows"]) and all(r["status"] == "absent" for r in d["rows"])


def collect():
    """Документы -> список поисков с приклеенным последним вердиктом."""
    docs = OrderedDict()
    for ident in documents():
        meta = load_meta(ident)
        log = read_log(ident)
        verdicts = latest_verdicts(ident)
        # Только последний поиск по каждой фамилии: повторные прогоны
        # (после починки конвейера, с другим порогом) иначе дублируют
        # строку и тянут за собой один и тот же вердикт. Полная история
        # остаётся в searches.jsonl.
        latest = {}
        for r in log:
            if r.get("type", "search") != "search":
                continue
            latest[r["surname"]] = r
        rows = []
        for r in latest.values():
            v = verdicts.get(r["surname"])
            rows.append({**r,
                         "status": (v or {}).get("status", "pending"),
                         "verdict": (v or {}).get("verdict", ""),
                         "confirmed": (v or {}).get("confirmed"),
                         "kin": (v or {}).get("kin"),
                         "persons": (v or {}).get("persons")})
        rows.sort(key=lambda r: r["date"])
        if rows or meta:
            docs[ident] = {"meta": meta, "rows": rows,
                           "coverage": coverage(ident),
                           "year": meta_year(meta)}
    # По году, а не по номеру дела: 407 это 1897-й, а 392 — 1888-й.
    # Дела без года в заголовке уходят в конец, порядок между ними прежний.
    return OrderedDict(sorted(docs.items(),
                              key=lambda kv: (kv[1]["year"] is None,
                                              kv[1]["year"] or 0, kv[0])))


# Порядок чипов — от «ничего нет» к «нашли и знаем кого»: так же читается
# и сам поиск. Пузыри «неясно» и «не проверена» появляются, только если такие
# строки есть: пустой чип обещал бы несуществующий срез.
CHIP_ORDER = ("no", "maybe", "ok", "wait", "todo")


def status_chips(searches) -> str:
    """Фильтр по итогу: три пузыря теми же цветами, что и сами итоги.

    Считается по строкам поисков, а не по документам: у одного документа
    итоги по двум фамилиям бывают разными, и «дел с находкой» и «находок»
    — разные числа. Число рядом с чипом — сколько строк он оставит.
    """
    seen = {}
    for r in searches:
        label, cls = row_badge(r)
        seen.setdefault(cls, [label, 0])
        seen[cls][1] += 1
    if len(seen) < 2:
        return ""            # выбирать не из чего — фильтр только мешал бы
    out = ["<div class=chips role=group aria-label='Фильтр по итогу'>"]
    for cls in CHIP_ORDER:
        if cls not in seen:
            continue
        label, n = seen[cls]
        # Подпись чипа набрана трижды, и это не описка. Видимая часть
        # разобрана на слово и хвост про родство, потому что гаснут они
        # порознь: в севшей шапке с набранной фамилией уходит хвост, на
        # узком экране — вся подпись, и остаются цвет с числом. Читалке
        # же нужна подпись целиком и всегда, поэтому рядом лежит третья,
        # уведённая с глаз: aria-label тут не годится — он перебивает
        # содержимое кнопки вместе с числом, а число меняется на ходу и
        # в атрибуте протухло бы.
        head, _, tail = label.partition(", ")
        out.append(f"<button type=button class='badge {cls} chip' "
                   f"data-s='{cls}' data-n='{n}' aria-pressed=false "
                   f"title='{e(label)}'>"
                   f"<span class=sr>{e(label)}</span>"
                   f"<span class=lbl aria-hidden=true>{e(head)}"
                   + (f"<span class=tail>, {e(tail)}</span>" if tail else "")
                   + f"</span><span class=n>{n}</span></button>")
    out.append("</div>")
    return "".join(out)


def nil_record(ident, d) -> list:
    """Дело без находок как запись для `journal/nils-*.js`.

    [дело, название, адрес, «читаемо 50%, 4 стр.», [[фамилия, итог], …]].
    Строку из записи собирает скрипт страницы, и та же запись — всё, что
    нужно фильтру: название и номер дела он берёт из самой строки, фамилию
    и итог — из невидимой метки поиска.
    """
    meta = d["meta"]
    bits = []
    read = readability(d.get("coverage"))
    if read:
        bits.append(f"читаемо {read[0]:.0%}")
    else:
        bits.append("читаемость не измерена")
    if meta.get("pages"):
        bits.append(f"{meta['pages']} стр.")
    return [ident, meta.get("title") or ident, meta.get("url", ""),
            ", ".join(bits),
            [[r["surname"], row_badge(r)[1]] for r in d["rows"]]]


def nil_item(ident, d) -> str:
    """Дело без находок одной строкой: название-ссылка, читаемость, страницы.

    Разметка та же, что собирает скрипт страницы из `nil_record`; здесь
    она нужна тестам и как образец. Под строкой лежат невидимые метки
    поисков — фамилия в `data-f` и итог в `data-s`, как у строк таблицы
    в карточке, — чтобы фильтр по фамилии и чипы считали такие дела
    наравне с остальными.
    """
    ident, title, url, bits, tags = nil_record(ident, d)
    name = (f"<a href='{e(docstore.view_url(url))}' target=_blank>{e(title)}</a>"
            if url else e(title))
    marks = "".join(f"<span hidden data-f='{e(f.lower())}' data-s='{s}'></span>"
                    for f, s in tags)
    return (f"<li class=nil-doc id='{e(ident)}'>{name} "
            f"<span class=nil-meta>({bits})</span>{marks}</li>")


# Списки «Ничего не найдено» лежат рядом со страницей, по файлу на год, и
# подгружаются, когда до них доходят: в октябре 2026-го они занимали больше
# половины журнала (1,0 из 1,8 МБ), и каждый день прибавлялось по полсотни
# выпусков. Файл — скрипт, а не JSON: `fetch` с диска (журнал, открытый
# двойным щелчком) браузер запрещает, а `<script src>` — нет.
NILS_DIR = "journal"
# Высота строки списка вместе с полями (21 + 6 px, см. .nil-doc в CSS):
# пустой список держит место под будущие строки, иначе подгрузка года
# сдвигала бы всё, что ниже, и переход по полосе лет промахивался бы.
NIL_ROW_PX = 27
# Сколько дел года видно сразу; остальные — под кнопкой «ещё N». Год 1912-й
# один занимал под сотню строк, и до следующего года приходилось листать
# список, который читают редко: важное в журнале — карточки с находками.
NIL_SHOWN = 5


def nils_chunk(key, records) -> tuple:
    """(имя файла, содержимое) для списка одного года."""
    body = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    js = f"journalNils({json.dumps(key)},{body});\n"
    return f"nils-{key}.js", js


def render(docs) -> str:
    """Страница журнала; списки без находок — см. `build`."""
    return build(docs)[0]


def build(docs) -> tuple:
    """(страница, {имя файла в journal/: содержимое}) — журнал целиком."""
    chunks = {}
    nil_rows = []           # записи текущего списка, пока он открыт
    mark = _mark()
    searches = [r for d in docs.values() for r in d["rows"]]
    names = {r["surname"].lower() for r in searches}
    found = sum(1 for r in searches if r["status"] == "found")
    absent = sum(1 for r in searches if r["status"] == "absent")
    unclear = sum(1 for r in searches if r["status"] == "unclear")
    todo = sum(1 for r in searches if r["status"] == "pending")

    out = ["<!doctype html><html lang=ru><head><meta charset=utf-8>",
           "<meta name=viewport content='width=device-width,initial-scale=1'>",
           f"<title>{SITE_TITLE}</title>",
           f"<meta name=description content='{SITE_DESCRIPTION}'>",
           f"<link rel=canonical href='{SITE_URL}'>",
           "<meta property='og:locale' content='ru_RU'>",
           "<meta property='og:type' content='website'>",
           f"<meta property='og:site_name' content='{SITE_TITLE}'>",
           f"<meta property='og:title' content='{SITE_TITLE}'>",
           f"<meta property='og:description' content='{SITE_DESCRIPTION}'>",
           f"<meta property='og:url' content='{SITE_URL}'>",
           f"<meta property='og:image' content='{SOCIAL_IMAGE_URL}'>",
           "<meta property='og:image:type' content='image/jpeg'>",
           "<meta property='og:image:width' content='1200'>",
           "<meta property='og:image:height' content='630'>",
           "<meta property='og:image:alt' content='Ять и надпись «Журнал "
           "генеалогических поисков»'>",
           f"<meta property='og:logo' content='{LOGO_URL}'>",
           "<meta name=twitter:card content='summary_large_image'>",
           f"<meta name=twitter:title content='{SITE_TITLE}'>",
           f"<meta name=twitter:description content='{SITE_DESCRIPTION}'>",
           f"<meta name=twitter:image content='{SOCIAL_IMAGE_URL}'>",
           "<meta name=twitter:image:alt content='Старинные книги, архивные "
           "листы и лупа на светлом столе'>",
           f"<link rel='icon' href='{_favicon()}'>",
           f"<style>{CSS}</style></head><body>",
           "<div class=wrap>",
           # Шапка едет со страницей, а прокрученная садится сверху,
           # сжавшись в две строки: знак с названием и счётчики, под ними
           # поиск с фильтром. Поле поиска при этом одно на всю страницу —
           # отдельная строка-двойник требовала бы держать в согласии и
           # текст, и фокус, и каретку.
           "<header class=bar id=bar>",
           # Уголок — часть шапки: пока шапка в потоке, он висит в углу окна,
           # севшая шапка уносит его с собой и сжимает.
           "<a href='https://github.com/Sacret/genealogy' target=_blank "
           "class=github-corner "
           "aria-label='Исходный код на GitHub'><svg width=80 height=80 "
           "viewBox='0 0 250 250' aria-hidden=true>"
           "<path d='M0,0 L115,115 L130,115 L142,142 L250,250 L250,0 Z'></path>"
           "<path d='M128.3,109.0 C113.8,99.7 119.0,89.6 119.0,89.6 C122.0,82.7 "
           "120.5,78.6 120.5,78.6 C119.2,72.0 123.4,76.3 123.4,76.3 C127.3,80.9 "
           "125.5,87.3 125.5,87.3 C122.9,97.6 130.6,101.9 134.4,103.2' "
           "fill=currentColor style='transform-origin: 130px 106px' "
           "class=octo-arm></path>"
           "<path d='M115.0,115.0 C114.9,115.1 118.7,116.5 119.8,115.4 L133.7,101.6 "
           "C136.9,99.2 139.9,98.4 142.2,98.6 C133.8,88.0 127.5,74.4 143.8,58.0 "
           "C148.5,53.4 154.0,51.2 159.7,51.0 C160.3,49.4 163.2,43.6 171.4,40.1 "
           "C171.4,40.1 176.1,42.5 178.8,56.2 C183.1,58.6 187.2,61.8 190.9,65.4 "
           "C194.5,69.0 197.7,73.2 200.1,77.6 C213.8,80.2 216.3,84.9 216.3,84.9 "
           "C212.7,93.1 206.9,96.0 205.4,96.6 C205.1,102.4 203.0,107.8 198.3,112.5 "
           "C181.9,128.9 168.3,122.5 157.7,114.1 C157.9,116.9 156.7,120.9 152.7,124.9 "
           "L141.0,136.5 C139.8,137.7 141.6,141.9 141.8,141.8 Z' "
           "fill=currentColor class=octo-body></path></svg></a>",
           "<div class=barmain>",
           "<h1>" + (f"<img class=mark alt='' src='{mark}'>" if mark else "")
           + "<span class=name>Журнал поисков</span></h1>",
           f"<p class=sub>{SITE_DESCRIPTION}</p>",
           "<div class=stats>",
           f"<div class=stat><b>{len(docs)}</b><span>документов</span></div>",
           f"<div class=stat><b>{len(searches)}</b><span>поисков</span></div>",
           f"<div class=stat><b>{len(names)}</b><span>фамилий</span></div>",
           f"<div class=stat><b>{found}</b><span>найдено</span></div>",
           f"<div class=stat><b>{absent}</b><span>не найдено</span></div>",
           f"<div class=stat><b>{unclear}</b><span>неясно</span></div>",
           f"<div class=stat><b>{todo}</b><span>не проверено</span></div>",
           "</div>",
           "</div>",
           year_strip(docs),
           "<div class=bartools>",
           "<input id=filter type=search placeholder='Фильтр по фамилии, "
           "документу или странице…' autocomplete=off>",
           status_chips(searches),
           "<p id=count class=count role=status aria-live=polite></p>",
           "</div>",
           "</header>",
           # Место, которое шапка занимала в потоке: пока она сидит сверху,
           # распорка держит её прежнюю высоту, и страница не дёргается.
           "<div class=barspace id=barspace></div>"]

    # Дела одного года собраны в блок, и метка года стоит над блоком, а не
    # у первого дела: год — свойство всей пачки. На широком экране метка
    # едет по левому полю до последнего дела своего года, и блок задаёт ей
    # границы. Дела уже отсортированы по годам, так что новая пачка — это
    # просто смена года; дела без года идут последними и все подряд, так
    # что пачка у них одна, к ней и ведёт пузырь «без года».
    # Якорь стоит снаружи блока нарочно: фильтр по фамилии прячет и дела, и
    # метку, а ссылка из полосы лет должна вести куда-то и тогда.
    # Внутри года карточки идут раньше списка «Ничего не найдено»: в 1911-м
    # за три сотни пустых выпусков иначе уходили бы редкие находки.
    # Сортировка устойчивая, так что годы и порядок дел внутри каждой из
    # двух групп остаются прежними.
    if COMPACT_ABSENT:
        years = {}
        for d in docs.values():
            years.setdefault(d.get("year"), len(years))
        docs = OrderedDict(sorted(
            docs.items(),
            key=lambda kv: (years[kv[1].get("year")], all_absent(kv[1]))))
    seen_year, open_block, open_nils = object(), False, False
    for ident, d in docs.items():
        meta, rows = d["meta"], d["rows"]
        title = meta.get("title") or ident
        url = meta.get("url", "")
        compact = COMPACT_ABSENT and all_absent(d)
        # Пустые дела стоят в конце своего года, так что список один на год
        # и закрывается сменой года.
        if open_nils and (not compact or d.get("year") != seen_year):
            out.append(close_nils(seen_year, nil_rows, chunks))
            open_nils, nil_rows = False, []
        if d.get("year") != seen_year:
            if open_block:
                out.append("</div>")
            seen_year, open_block = d.get("year"), True
            label = str(seen_year) if seen_year else "без года"
            anchor = year_anchor(seen_year) if seen_year else NOYEAR_ANCHOR
            out.append(f"<div class=year-mark id='{anchor}'></div>")
            out.append("<div class=year-block>")
            # Год уже назван в строке под заголовком каждого дела, так что
            # метка — чистая навигация глазом, и читалке её повторять
            # незачем. Надпись обёрнута в span: на широком экране липнет к
            # верху окна именно он, а сама метка растянута на блок.
            out.append("<div class=year-tag aria-hidden=true>"
                       f"<span>{label}</span></div>")
        if compact:
            open_nils = True
            nil_rows.append(nil_record(ident, d))
            continue
        out.append(f"<section class=doc id='{e(ident)}'>")
        out.append(f"<h2>{e(title)}</h2>")
        bits = [f"<code>{e(ident)}</code>"]
        if d.get("year"):
            bits.insert(0, f"<b>{d['year']}</b>")
        if url:
            bits.append(f"<a href='{e(docstore.view_url(url))}' "
                        f"target=_blank>{e(url)}</a>")
        if meta.get("pages"):
            bits.append(f"{meta['pages']} стр.")
        if meta.get("dpi"):
            bits.append(f"{meta['dpi']} dpi")
        out.append(f"<div class=meta>{' · '.join(bits)}</div>")

        cov = d.get("coverage")
        if readability(cov):
            pct, cls = readability(cov)
            ok = cov["total"] - cov["weak"]
            out.append(
                "<div class=cov><span class='badge " + cls + "'>"
                + f"читаемо {pct:.0%}</span> {ok} стр. распознаны надёжно, "
                + f"{cov['weak']} — нет (из них {cov['rescued']} перечитаны "
                + "полосами). «Не найдена» на ненадёжной странице не "
                + "гарантирует отсутствия.</div>")
        elif meta.get("pruned"):
            out.append("<div class=cov><span class='badge wait'>не измерено</span>"
                       " сканы вычищены — для замера надёжности их нужно "
                       "дотянуть заново.</div>")

        if not rows:
            out.append("<p class=empty>По этому документу ещё ничего не искали.</p>"
                       "</section>")
            continue

        # Таблица свёрнута: на виду остаётся ответ по каждой фамилии, а
        # подробности — даты, число кандидатов, страницы, текст вердикта —
        # разворачиваются по клику. Документов много, и при развёрнутых
        # таблицах главный вопрос к журналу («искали ли это и чем кончилось»)
        # тонет в подробностях проверки.
        rank = {"found": 0, "unclear": 1, "pending": 1, "absent": 2}
        chips = []
        for r in sorted(rows, key=lambda r: (rank[r["status"]], r["surname"].lower())):
            label, cls = row_badge(r)
            chips.append(f"<span class='badge {cls} sum-badge'>"
                         f"{e(r['surname'])} — {label}</span>"
                         + person_links(r, ident))
        word = plural(len(rows), "поиск", "поиска", "поисков")
        out.append("<details class=searches><summary>" + "".join(chips)
                   + f"<span class=sum-count>{len(rows)} {word}</span></summary>")
        out.append("<table><thead><tr><th>Дата</th><th>Фамилия</th>"
                   "<th class=num>Кандидатов</th><th>Страницы</th>"
                   "<th>Итог</th></tr></thead><tbody>")
        for r in rows:
            label, cls = row_badge(r)
            pages = r.get("pages_with_hits") or []
            # Страницы с подтверждённой находкой выделены жирным, и только
            # к ним журнал подставляет вырезку. Берутся они из поля
            # `confirmed` вердикта: вытаскивать номера из его текста
            # (что делалось раньше) нельзя — там названы и отклонённые
            # кандидаты, и находки в соседних томах, так что 'Текучевъ'
            # на стр. 336 попадал в журнал как найденный Могучевъ.
            # Для старых вердиктов, записанных без поля, остаётся разбор
            # текста: он врёт, но реже, чем пустота на месте находки.
            confirmed, kin = confirmed_pages(r)
            # Подтверждённая страница может не значиться среди кандидатов:
            # поиск её не нашёл, а глаз нашёл. Так вышло с фельдшером
            # Могучевым на стр. 104 тома bv0000039 — склейка переносов
            # съела фамилию как токен, страница в журнал не попала вовсе,
            # и находка выглядела списком отклонённых кандидатов без
            # единого выделенного номера. Поэтому список страниц — это
            # объединение кандидатов с подтверждёнными.
            pages = sorted(set(pages) | confirmed, key=_page_key)
            links = []
            for p in pages:
                cl = (" class=hit" if p in kin else
                      " class=maybe" if p in confirmed else "")
                links.append(f"<a{cl} href='{e(docstore.page_url(meta, p))}' "
                             f"target=_blank>{e(p)}</a>")
            # Название и номер дела фильтр берёт из заголовка карточки,
            # а не из строки: повторённые в каждой строке, они весили
            # больше самих строк. Здесь — только то, что у строки своё.
            out.append(f"<tr data-f='{e(r['surname'].lower())}' "
                       f"data-s='{cls}'"
                       + (f" data-p='{e(' '.join(pages).lower())}'"
                          if pages else "") + ">")
            out.append(f"<td class=when>{e(r['date'][:16].replace('T', ' '))}</td>")
            out.append(f"<td class=surname>{e(r['surname'])}</td>")
            out.append(f"<td class=num data-l='Кандидатов'>{r['hits']}</td>")
            out.append(f"<td class=pages data-l='Страницы'>"
                       f"{', '.join(links) or '—'}</td>")
            note = (f"<div class=note>"
                    f"{markup(r['verdict'], docs.keys(), ident)}</div>"
                    if r["verdict"] else "")
            shots = ""
            people = roster()
            for page, files in group_by_page(
                    crops_for(ident, r["surname"], confirmed)):
                who = ("родство подтверждено" if str(page) in kin
                       else "родство не установлено")
                mark_cls = "hit" if str(page) in kin else "maybe"
                pid = (r.get("persons") or {}).get(str(page))
                named = (person_link(pid, people[pid]) if pid in people else "")
                many = (" · вырезок несколько: на странице стоят однофамильцы, "
                        "кто из них кто — сказано в вердикте"
                        if len(files) > 1 else "")
                shots += (f"<div class=cropgroup>"
                          f"<div class='cap crophead'>стр. {page} · "
                          f"<span class='badge {mark_cls}'>{who}</span>"
                          f"{named}{many}</div>")
                shots += "".join(
                    shot_html(ident, r["surname"], page, f) for f in files)
                shots += "</div>"
            out.append(f"<td class=result><span class='badge {cls}'>{label}"
                       f"</span>{note}{shots}</td>")
            out.append("</tr>")
        out.append("</tbody></table></details></section>")

    if open_nils:
        out.append(close_nils(seen_year, nil_rows, chunks))
    if open_block:
        out.append("</div>")
    out.append(
        "<footer><section aria-labelledby=about-title>"
        "<h2 id=about-title>О журнале</h2>"
        "<p>Это рабочий журнал поиска людей в исторических книгах, "
        "газетах и официальных изданиях. Каждая строка — проверка одной "
        "фамилии в одном документе: сначала OCR находит возможные "
        "совпадения, затем они сверяются со сканом глазами.</p>"
        "<p>Поэтому «не найдена» означает, что фамилия не обнаружена в "
        "доступном скане с указанными полнотой и качеством, а не доказывает, "
        "что человека не существовало или его никогда не упоминали.</p>"
        "<ul class=legend>"
        "<li><span class='badge ok'>родство подтверждено</span> источник и "
        "известные сведения позволяют уверенно установить человека;</li>"
        "<li><span class='badge maybe'>родство не установлено</span> фамилия "
        "найдена, но данных для отождествления недостаточно;</li>"
        "<li><span class='badge no'>не найдена</span> проверка завершена без "
        "подтверждённого совпадения;</li>"
        "<li><span class='badge wait'>неясно / не проверена</span> состояние "
        "скана не позволяет сделать вывод или работа ещё не закончена.</li>"
        "</ul>"
        "<p>Совпадения фамилии и места сами по себе не подтверждают родство: "
        "для этого нужны согласующиеся имена, даты, занятие, адрес или другие "
        "связи с уже известной <a href='https://family.sacret.ru/'>"
        "родословной</a>.</p>"
        "</section>"
        "<p class=author>Автор проекта — <a href='https://sacret.ru/'>"
        "Анастасия Абакумова</a>. Сайт сделан с помощью "
        "<a href='https://claude.com/claude-code'>Claude Code</a>.</p>"
        "<p class=build>Пересобирается автоматически при каждом поиске. "
        "Источник — <code>&lt;документ&gt;/searches.jsonl</code>.</p></footer>")
    out.append("</div>")   # .wrap
    out.append(
        "<button id=totop class=totop type=button aria-label='Наверх' "
        "title='Наверх'><svg viewBox='0 0 24 24' fill=none stroke=currentColor "
        "stroke-width=2.4 stroke-linecap=round stroke-linejoin=round "
        "aria-hidden=true><path d='M12 19V5M5 12l7-7 7 7'/></svg></button>")
    # Окно для вырезки — одно на всю страницу: пятьдесят копий одной и той
    # же разметки, по одной на картинку, весили бы столько же, сколько сами
    # вырезки. Стоит вне .wrap: модальное окно всё равно рисуется поверх
    # страницы, а внутри колонки его легко принять за часть текста.
    out.append(
        "<dialog id=lb class=lb aria-label='Вырезка из скана'>"
        "<div class=lbbar>"
        "<span class=lbtitle id=lbtitle></span>"
        "<button id=lbout type=button aria-label='Уменьшить' "
        "title='Уменьшить (−)'>−</button>"
        "<span class=lbzoom id=lbzoom role=status></span>"
        "<button id=lbin type=button aria-label='Увеличить' "
        "title='Увеличить (+)'>+</button>"
        "<button id=lbfit type=button title='Вписать в окно (0)'>по окну</button>"
        "<button id=lbpage type=button title='Страница целиком или одна "
        "вырезка (п)'>страница целиком</button>"
        "<a id=lbfull href='#' title='Открыть файл вырезки'>полный размер</a>"
        # Фокус при открытии — на крестике: окно всё равно закрывают чаще,
        # чем крутят, а без autofocus браузер ставит его на первую кнопку —
        # «уменьшить», у которой в этот миг обычно нечего уменьшать.
        "<button id=lbclose type=button autofocus aria-label='Закрыть' "
        "title='Закрыть (Esc)'>×</button>"
        "</div>"
        "<div class=lbstage id=lbstage><div class=lbpad>"
        "<div class=lbshell><img id=lbimg alt=''>"
        "<div class=lbframe id=lbframe hidden></div>"
        "</div></div></div>"
        "</dialog>")
    out.append("<script>" + JS.replace("__NIL_SHOWN__", str(NIL_SHOWN))
               + "</script></body></html>")
    return "\n".join(out), chunks


def close_nils(year, records, chunks) -> str:
    """Список «Ничего не найдено» года: заголовок с числом и пустое место.

    Строки приходят из `journal/nils-<год>.js`; в адресе файла — хэш
    содержимого, чтобы браузер не взял из кэша вчерашний список к
    сегодняшней странице.
    """
    key = year_anchor(year) if year else NOYEAR_ANCHOR
    name, js = nils_chunk(key, records)
    chunks[name] = js
    ver = hashlib.sha1(js.encode("utf-8")).hexdigest()[:10]
    n = len(records)
    # Место держится только под видимое: первые NIL_SHOWN строк и кнопку.
    rows = min(n, NIL_SHOWN) + (n > NIL_SHOWN)
    return (f"<div class=nils data-key='{key}' "
            f"data-src='{NILS_DIR}/{name}?v={ver}'>"
            f"<p class=nil-head>Ничего не найдено <span class=nil-n>· {n}</span>"
            "</p>"
            f"<ul style='min-height:{rows * NIL_ROW_PX}px'></ul></div>")


def rebuild() -> pathlib.Path:
    page, chunks = build(collect())
    folder = ROOT / NILS_DIR
    folder.mkdir(exist_ok=True)
    for name, js in chunks.items():
        path = folder / name
        # Не переписывать неизменившийся файл: иначе git видел бы правку
        # каждого года после каждого поиска, хотя менялся один.
        if not path.exists() or path.read_text(encoding="utf-8") != js:
            docstore.write_atomic(path, js)
    # Год, из которого пустые дела ушли (нашлось что-то, сменился год в
    # заголовке), оставил бы файл, на который страница уже не ссылается.
    for stale in folder.glob("nils-*.js"):
        if stale.name not in chunks:
            stale.unlink()
    dst = ROOT / "journal.html"
    docstore.write_atomic(dst, page)
    return dst


if __name__ == "__main__":
    print(rebuild())
