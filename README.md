# Localization project

Tłumacz plików Java `.properties` przez Gemini. Jedno narzędzie, `localizer.py`, działa na plikach z dowolnej
lokalizacji (bez kopiowania do `input/`), więc może go wywoływać człowiek albo asystent z innego projektu.

## Instalacja

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt     # Windows
```

Klucz API w pliku `.env` obok skryptu (nie trafia do gita, nigdy nie jest wypisywany):

```env
GEMINI_API_KEY=TUTAJ_WKLEJ_TWOJ_KLUCZ_API
```

Opcjonalnie `GEMINI_MODEL` (domyślnie `gemini-3.8-flash`; `gemini-2.5-flash` jest niedostępny dla nowych użytkowników) albo
`--model`. Listę modeli dla klucza pokazuje polecenie `models`. Połączenie SSL używa magazynu certyfikatów systemu
(`truststore`), co jest potrzebne za firmowym proxy z własnym CA.

## Polecenia

Wszystkie ścieżki mogą być bezwzględne. Opcje wspólne (`--engine`, `--model`, `--glossary`) stoją **przed** nazwą polecenia.

| Polecenie | Zastosowanie |
| :--- | :--- |
| `ping` | jedno zapytanie testowe: sprawdza klucz i model |
| `models` | lista modeli dostępnych dla klucza (gdy model wycofano) |
| `translate --input PLIK [--input PLIK2] --target es fr ko --outdir KATALOG [--src en]` | tłumaczenie na kolejne języki |
| `review --lang de --source PLIK_EN --current PLIK_DE --outdir KATALOG` | przegląd istniejącego tłumaczenia (poprawia tylko realne błędy), raport zmian |
| `validate --source PLIK_EN --target PLIK [PLIK ...] [--lang es]` | kontrola: klucze, zmienne, polskie znaki, hangul, wartości niezmienione |

Przykład (z katalogu projektu, interpreter z `.venv`):

```bash
.venv/Scripts/python.exe localizer.py translate --input D:/x/openapi-docs_en.properties --target es fr ko --outdir D:/tmp/out
.venv/Scripts/python.exe localizer.py validate --source D:/x/openapi-docs_en.properties --target D:/tmp/out/openapi-docs_es.properties
.venv/Scripts/python.exe localizer.py review --lang de --source D:/x/openapi-docs_en.properties --current D:/x/openapi-docs_de.properties --outdir D:/tmp/rev
```

Skróty `translate.py`, `review_de.py`, `validate.py` wywołują te same polecenia (`python translate.py --input ...`).

## Jak to działa

- **Unikalne wartości.** Tłumaczy się każdy powtarzający się tekst raz, a wynik trafia do wszystkich kluczy. Dla katalogów
  opisów API (3443 klucze, 714 unikalnych tekstów) to ok. 20 zapytań na język zamiast ok. 115.
- **Pamięć podręczna** (`--cache`, domyślnie `KATALOG/translations_cache.json`), zapisywana po każdej paczce. Po błędzie API
  wystarczy uruchomić to samo polecenie ponownie, a pliki z kilku repozytoriów mogą dzielić jedną pamięć (osobne wywołania
  z tym samym `--cache`).
- **Format wymiany JSON** (id → tekst) i kontrola każdej odpowiedzi: te same id, brak pustych, te same zmienne i znaczniki
  (`{0}`, `%s`, `\n`, HTML, `{@link ...}`, `` `kod` ``), brak prawdziwych łamań linii. Błędne pozycje są ponawiane
  pojedynczo z podpowiedzią. Jeśli to nie pomoże, tekst zostaje w oryginale, a lista trafia do `failed_<język>.txt`
  (kod wyjścia 3).
- **Powtórzenia przy błędach API** (limit zapytań, 503): do 5 prób z rosnącą przerwą.
- **Słownik** `glossary.json`: `keep` (terminy bez tłumaczenia, np. `Case`, `TypeCase`) i `terms` (stałe tłumaczenia per język,
  np. `de`: Fall, Falltyp, Fallgruppe, Lager, Knoten).
- **Pliki:** UTF-8 (surowe znaki), jeden wpis w jednej linii (wartości wieloliniowe z `\` na końcu są odrzucane), komentarze
  i puste linie zostają. Nazwa pliku wynikowego: `_en` zastępuje `_<język>` (`openapi-docs_en.properties` →
  `openapi-docs_es.properties`).
- `--engine fake`: bez sieci, tłumaczenie to `[kod] tekst`. Służy do sprawdzenia potoku i ścieżek.

## Przegląd `review`

Dla każdej pary (źródło, obecne tłumaczenie) model zwraca końcowy tekst i krótką uwagę. Zmiany z błędnymi zmiennymi są
odrzucane (zostaje obecny tekst). Wynik: plik `KATALOG/<nazwa pliku>` z naniesionymi poprawkami oraz
`review_<język>_report.txt` (klucz, źródło, było, jest, uwaga). Raport warto przejrzeć przed przeniesieniem pliku.
