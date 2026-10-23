#!/usr/bin/env python
"""Uzupełnienie katalogów opisów API (openapi-docs_<język>.properties) o brakujące klucze.

Wejściem są fragmenty zapisywane przez generator REST (mercury-ws-app-rest-generator) po każdym budowaniu:
  <generator>/target/openapi-docs-missing/openapi-docs-missing_<język>.properties
(klucz=tekst źródłowy z adnotacji @WSDLDocumentation albo Javadoc). Skrypt:
  1. łączy braki ze wszystkich języków i przypisuje każdy klucz do katalogu (repozytorium), w którym są klucze
     tego samego interfejsu (pierwszy segment klucza),
  2. tłumaczy teksty: --src (domyślnie pl) -> en, potem en -> de es fr ko (localizer.py, Gemini),
  3. waliduje, przegląda niemiecki (review) i wstawia brakujące klucze w kolejności alfabetycznej do katalogów
     wszystkich języków. Istniejących kluczy nie zmienia.

Domyślnie to tylko PLAN: skrypt niczego nie wysyła i nie zmienia plików. Dopiero --apply tłumaczy (teksty opisów API
trafiają wtedy do Gemini) i zapisuje katalogi.

Przykład (Windows, z katalogu projektu):
  .venv/Scripts/python.exe openapi_docs_sync.py ^
      --missing D:/workspace/git/mercury/mercury-ws-app-rest-generator/target/openapi-docs-missing ^
      --catalog D:/workspace/git/mercury-lib/mercury-ws-server-api/src/main/resources/META-INF/mercury ^
      --catalog D:/workspace/git/mercury/mercury-ws-app/src/main/resources/META-INF/mercury --apply

Kody wyjścia: 0 - gotowe (albo nic do zrobienia), 2 - błąd danych (np. klucz bez katalogu), 3 - błąd tłumaczenia.
"""
import argparse
import io
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LANGS = ["pl", "en", "de", "es", "fr", "ko"]
CATALOG = "openapi-docs_%s.properties"
FRAGMENT = "openapi-docs-missing_%s.properties"


def read_lines(path):
    with io.open(path, encoding="utf-8", newline="") as f:
        return f.read()


def parse_entries(path):
    """Wpisy klucz=wartość (komentarze i puste linie pomijane); wartość zostaje w postaci z pliku."""
    entries = {}
    for line in read_lines(path).splitlines():
        if line.strip() and not line.startswith("#"):
            key, value = line.split("=", 1)
            entries[key] = value
    return entries


def write_entries(path, entries, header=None):
    lines = [header] if header else []
    lines += ["%s=%s" % (k, v) for k, v in entries.items()]
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines) + "\n")


def first_segment(key):
    return key.split(".", 1)[0]


def assign_catalogs(keys, catalogs, src):
    """Klucz trafia do katalogu, który ma klucze tego samego interfejsu (pierwszy segment) w języku źródłowym."""
    prefixes = {}
    for cat in catalogs:
        path = cat / (CATALOG % src)
        if not path.exists():
            continue
        for key in parse_entries(path):
            prefixes.setdefault(first_segment(key), cat)
    assigned, unknown = {}, []
    for key in keys:
        cat = prefixes.get(first_segment(key))
        if cat is None:
            unknown.append(key)
        else:
            assigned.setdefault(cat, []).append(key)
    return assigned, unknown


def run_localizer(args, *cmd):
    base = [sys.executable, str(HERE / "localizer.py"), "--engine", args.engine]
    result = subprocess.run(base + list(cmd), cwd=str(HERE))
    return result.returncode


def merge_into_catalog(path, new_entries):
    """Wstawia nowe klucze w kolejności alfabetycznej (jak w katalogu); zachowuje zakończenia linii."""
    text = read_lines(path)
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(eol)
    trailing = lines[-1] == ""
    if trailing:
        lines = lines[:-1]
    existing = set(l.split("=", 1)[0] for l in lines if l.strip() and not l.startswith("#"))
    added = 0
    for key in sorted(new_entries):
        if key in existing:
            continue
        pos = len(lines)
        for i, l in enumerate(lines):
            if l.strip() and not l.startswith("#") and l.split("=", 1)[0] > key:
                pos = i
                break
        lines.insert(pos, "%s=%s" % (key, new_entries[key]))
        added += 1
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write(eol.join(lines) + (eol if trailing else ""))
    return added


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--missing", required=True, help="katalog target/openapi-docs-missing generatora")
    ap.add_argument("--catalog", action="append", required=True,
                    help="katalog z openapi-docs_<język>.properties (można powtarzać)")
    ap.add_argument("--src", default="pl", help="język tekstów w fragmentach (domyślnie pl)")
    ap.add_argument("--engine", choices=["gemini", "fake"], default="gemini")
    ap.add_argument("--apply", action="store_true", help="przetłumacz i zapisz katalogi (bez tego tylko plan)")
    ap.add_argument("--workdir", help="katalog roboczy (domyślnie tymczasowy)")
    args = ap.parse_args()

    missing_dir = Path(args.missing)
    catalogs = [Path(c) for c in args.catalog]

    # klucze brakujące w danym języku i teksty źródłowe
    missing_by_lang, texts, no_text = {}, {}, set()
    for lang in LANGS:
        fragment = missing_dir / (FRAGMENT % lang)
        if not fragment.exists():
            continue
        entries = parse_entries(fragment)
        missing_by_lang[lang] = set(entries)
        for key, value in entries.items():
            texts.setdefault(key, value)
        for line in read_lines(fragment).splitlines():
            if line.startswith("# BRAK TEKSTU ŹRÓDŁOWEGO"):
                no_text.add(line.rsplit(": ", 1)[-1])
    if not missing_by_lang:
        print("Brak fragmentów w %s - nie ma czego uzupełniać." % missing_dir)
        return 0
    all_keys = sorted(texts)
    print("Brakujące klucze: %d (języki z brakami: %s)" % (len(all_keys), ", ".join(sorted(missing_by_lang))))
    for key in sorted(no_text):
        print("  UWAGA: brak tekstu źródłowego (tekst stały generatora, uzupełnij ręcznie): %s" % key)

    assigned, unknown = assign_catalogs(all_keys, catalogs, args.src)
    if unknown:
        print("Klucze bez katalogu (żaden --catalog nie ma kluczy tego interfejsu):")
        for key in unknown:
            print("  " + key)
        return 2
    for cat, keys in assigned.items():
        print("Katalog %s: %d kluczy" % (cat, len(keys)))
        for key in keys:
            print("  " + key)
    if not args.apply:
        print("\nTo był plan. Aby przetłumaczyć (wysyłka tekstów do Gemini) i zapisać katalogi, dodaj --apply.")
        return 0

    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="openapi_docs_sync_"))
    work.mkdir(parents=True, exist_ok=True)
    cache = work / "translations_cache.json"
    others = [l for l in LANGS if l not in (args.src, "en")]
    for n, (cat, keys) in enumerate(sorted(assigned.items(), key=lambda kv: str(kv[0]))):
        out = work / ("catalog%d" % n)
        out.mkdir(exist_ok=True)
        src_file = out / (FRAGMENT % args.src)
        write_entries(src_file, {k: texts[k] for k in keys})
        step1 = out / "en"
        step2 = out / "other"
        # 1) źródło -> angielski (jeśli źródłem nie jest angielski)
        if args.src != "en":
            if run_localizer(args, "translate", "--input", str(src_file), "--src", args.src, "--target", "en",
                             "--outdir", str(step1), "--cache", str(cache)) != 0:
                return 3
            en_file = step1 / (FRAGMENT % "en")
        else:
            en_file = src_file
        # 2) angielski -> pozostałe języki
        if run_localizer(args, "translate", "--input", str(en_file), "--src", "en", "--target", *others,
                         "--outdir", str(step2), "--cache", str(cache)) != 0:
            return 3
        results = {args.src: src_file, "en": en_file}
        for lang in others:
            results[lang] = step2 / (FRAGMENT % lang)
        # 3) walidacja i przegląd niemieckiego (wielkie litery rzeczowników, terminologia)
        for lang in others:
            if run_localizer(args, "validate", "--source", str(en_file), "--target", str(results[lang]),
                             "--lang", lang) != 0:
                print("Walidacja %s nie przeszła (%s)." % (lang, results[lang]))
                return 3
        if "de" in results:
            reviewed = out / "de_review"
            if run_localizer(args, "review", "--lang", "de", "--source", str(en_file), "--current",
                             str(results["de"]), "--outdir", str(reviewed), "--cache", str(cache)) != 0:
                return 3
            results["de"] = reviewed / (FRAGMENT % "de")
        # 4) wstawienie do katalogów
        for lang in LANGS:
            if lang not in results:
                continue
            fresh = parse_entries(results[lang])
            wanted = {k: v for k, v in fresh.items() if k in keys and k in missing_by_lang.get(lang, set())}
            if not wanted:
                continue
            added = merge_into_catalog(cat / (CATALOG % lang), wanted)
            print("[%s] %s: dodano %d kluczy" % (lang, cat / (CATALOG % lang), added))
    print("\nGotowe. Zweryfikuj diff katalogów, przebuduj lib/aplikację i sprawdź, że raport generatora jest pusty.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
