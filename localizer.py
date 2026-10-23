#!/usr/bin/env python
"""Tłumacz plików Java .properties (Gemini). Jedno narzędzie z podpoleceniami, przeznaczone do wywołań z linii poleceń
(także przez asystenta) na dowolnych ścieżkach, bez kopiowania plików do katalogu input/.

  python localizer.py ping       [--model M]
  python localizer.py models
  python localizer.py translate  --input PLIK [--input PLIK2 ...] --target es fr ko --outdir KATALOG [--src en]
  python localizer.py review     --lang de --source PLIK_EN --current PLIK_DE --outdir KATALOG
  python localizer.py validate   --source PLIK_EN --target PLIK [PLIK ...] [--lang es]

Zasady:
- Pliki: UTF-8 (surowe znaki), jeden wpis w jednej linii, komentarze i puste linie zostają bez zmian.
- Tłumaczone są unikalne wartości (powtórzenia raz), wynik trafia do wszystkich kluczy. Wyniki zapisuje pamięć podręczna
  (--cache, domyślnie KATALOG/translations_cache.json) po każdej paczce, więc po błędzie wystarczy uruchomić ponownie.
- Wartości są wysyłane do API jako JSON (id -> tekst), a odpowiedź jest sprawdzana: te same id, brak pustych, te same
  zmienne i znaczniki ({0}, %s, \\n, HTML, {@link ...}, `kod`). Błędne pozycje są ponawiane pojedynczo, a gdy nadal są
  błędne, nie trafiają do pamięci podręcznej i do raportu (plik wynikowy ma wtedy tekst źródłowy, kod wyjścia 3).
- Klucz API: GEMINI_API_KEY z pliku .env obok tego skryptu. Nigdy nie jest wypisywany.
- --engine fake: bez sieci, tłumaczenie to "[kod] tekst" (do testów potoku).
"""
import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

LANGUAGE_NAMES = {
    "en": "English", "pl": "Polish", "de": "German", "es": "Spanish", "fr": "French", "ko": "Korean",
    "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "cs": "Czech", "ja": "Japanese", "zh": "Chinese",
}

TOKEN_RE = re.compile(
    r"\{@[a-zA-Z]+[^}]*\}|\{\d+\}|\{[A-Za-z0-9_.]+\}|%[0-9]*\$?[a-zA-Z]|\\[ntr]|\\u[0-9a-fA-F]{4}|</?[A-Za-z][^>]*>|`[^`]*`"
)
POLISH_RE = re.compile("[ąęłśźżćĄĘŁŚŹŻĆ]")
HANGUL_RE = re.compile("[가-힣ᄀ-ᇿ㄰-㆏]")
LETTER_RE = re.compile("[A-Za-z]")


# ----------------------------------------------------------------------------------------------------------------------
# Pliki .properties
# ----------------------------------------------------------------------------------------------------------------------

def parse_properties(path):
    """Lista wpisów (klucz, wartość); dla komentarzy i pustych linii klucz to None, a wartość cała linia."""
    text = Path(path).read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    entries = []
    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped[0] in "#!" or "=" not in line:
            entries.append((None, line))
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if (len(value) - len(value.rstrip("\\"))) % 2 == 1:
            raise ValueError(f"{path}:{n}: wartość wieloliniowa (\\ na końcu linii) nie jest obsługiwana")
        entries.append((key.strip(), value))
    return entries


def as_dict(entries):
    result = {}
    for key, value in entries:
        if key is not None and key not in result:
            result[key] = value
    return result


def write_properties(path, entries, convert):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    lines = [value if key is None else f"{key}={convert(value)}" for key, value in entries]
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write("\n".join(lines) + "\n")


def output_name(input_path, src, tgt):
    name = Path(input_path).name
    replaced = re.sub(rf"_{re.escape(src)}(\.properties)$", rf"_{tgt}\1", name)
    return replaced if replaced != name else f"{Path(name).stem}_{tgt}.properties"


# ----------------------------------------------------------------------------------------------------------------------
# Kontrola jakości pojedynczej wartości
# ----------------------------------------------------------------------------------------------------------------------

def tokens(text):
    return Counter(TOKEN_RE.findall(text))


def problems(source, target):
    """Lista problemów tłumaczenia pojedynczej wartości (pusta = poprawne)."""
    found = []
    if not isinstance(target, str) or not target.strip():
        return ["pusty tekst"]
    if "\n" in target or "\r" in target:
        found.append("prawdziwy znak nowej linii zamiast \\n")
    if tokens(source) != tokens(target):
        missing = tokens(source) - tokens(target)
        extra = tokens(target) - tokens(source)
        found.append(f"zmienne/znaczniki: brak {sorted(missing)}, nadmiar {sorted(extra)}")
    return found


def strip_tokens(text):
    return TOKEN_RE.sub("", text)


# ----------------------------------------------------------------------------------------------------------------------
# Silniki
# ----------------------------------------------------------------------------------------------------------------------

def load_glossary(path):
    path = Path(path) if path else HERE / "glossary.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def glossary_text(glossary, lang):
    parts = []
    keep = glossary.get("keep", [])
    if keep:
        parts.append("Keep these terms exactly as written, untranslated: " + ", ".join(keep) + ".")
    parts.extend(glossary.get("style", []))
    parts.extend(glossary.get("style_by_lang", {}).get(lang, []))
    terms = glossary.get("terms", {}).get(lang, {})
    if terms:
        parts.append("Use these term translations consistently: " + "; ".join(f'"{k}" -> "{v}"' for k, v in terms.items()) + ".")
    return "\n".join(parts)


def clean_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    return json.loads(text)


def with_retry(fn, attempts=5):
    delay = 4
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # sieć, limit zapytań, niepoprawny JSON
            if i == attempts - 1:
                raise
            print(f"  błąd ({type(e).__name__}: {str(e)[:140]}), ponowienie za {delay}s", flush=True)
            time.sleep(delay)
            delay *= 2


class GeminiEngine:
    def __init__(self, model):
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
        try:  # magazyn certyfikatów systemu (firmowe proxy z własnym CA); weryfikacja SSL zostaje włączona
            import truststore
            truststore.inject_into_ssl()
        except ImportError:
            pass
        key = os.getenv("GEMINI_API_KEY")
        if not key or key == "TUTAJ_WKLEJ_TWOJ_KLUCZ_API":
            raise SystemExit("Brak poprawnego GEMINI_API_KEY w pliku .env obok localizer.py")
        from google import genai
        from google.genai import types
        self.model = model
        self.types = types
        self.client = genai.Client(api_key=key)

    def complete(self, prompt):
        config = self.types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2)
        return self.client.models.generate_content(model=self.model, contents=prompt, config=config).text

    def ask(self, prompt):
        return with_retry(lambda: clean_json(self.complete(prompt)))

    def list_models(self):
        return sorted(m.name for m in self.client.models.list())

    def translate_batch(self, items, src, tgt, glossary, hint=""):
        prompt = f"""You are a professional software localization translator for the API documentation of an enterprise
case-management product (OpenAPI descriptions of services, operations, parameters and return values).
Translate the texts from {LANGUAGE_NAMES.get(src, src)} into {LANGUAGE_NAMES.get(tgt, tgt)}.

The input is a JSON object mapping ids to texts. Return a JSON object with exactly the same ids and the translated texts.

RULES:
1. Keep placeholders and code unchanged: {{0}}, {{name}}, %s, %d, HTML tags, {{@link ...}} and {{@code ...}} elements,
   `backtick code`, class, method, parameter and property names.
2. Escape sequences are written as two characters. Keep a backslash followed by n exactly so; never insert real line breaks.
3. Keep the style of the source: the same capitalization of the first letter, the same final punctuation, the same
   register (descriptions of operations are nouns or short sentences, parameter descriptions are short phrases).
4. Be concise, idiomatic and consistent for technical documentation read by developers.
{glossary_text(glossary, tgt)}
{hint}
Input:
{json.dumps(items, ensure_ascii=False, indent=0)}"""
        return self.ask(prompt)

    def review_batch(self, items, src, tgt, glossary):
        prompt = f"""You are a native-speaker senior {LANGUAGE_NAMES.get(tgt, tgt)} reviewer of software documentation.
For every id compare the current {LANGUAGE_NAMES.get(tgt, tgt)} translation with the {LANGUAGE_NAMES.get(src, src)} source.
Fix only real problems: mistranslations, wrong terminology, grammar and spelling errors, awkward or unidiomatic phrasing.
If the current translation is accurate and natural, return it unchanged with an empty note.
Keep placeholders and code unchanged ({{0}}, %s, HTML tags, {{@link ...}}, `code`, backslash-n sequences) and never insert real
line breaks. Keep the style (first-letter capitalization, final punctuation).
{glossary_text(glossary, tgt)}

The input is a JSON object: id -> {{"en": source, "current": current translation}}.
Return a JSON object: id -> {{"text": the final translation, "note": a short reason in English or empty}}.

Input:
{json.dumps(items, ensure_ascii=False, indent=0)}"""
        return self.ask(prompt)


class FakeEngine:
    """Bez sieci: tłumaczenie to [kod] tekst, przegląd zmienia każdą dziesiątą pozycję (test potoku)."""

    def translate_batch(self, items, src, tgt, glossary, hint=""):
        return {k: f"[{tgt}] {v}" for k, v in items.items()}

    def review_batch(self, items, src, tgt, glossary):
        out = {}
        for n, (k, v) in enumerate(items.items()):
            changed = n % 10 == 0
            out[k] = {"text": v["current"] + (" (popr.)" if changed else ""), "note": "test" if changed else ""}
        return out


def make_engine(args):
    return FakeEngine() if args.engine == "fake" else GeminiEngine(args.model)


# ----------------------------------------------------------------------------------------------------------------------
# Pamięć podręczna
# ----------------------------------------------------------------------------------------------------------------------

def load_cache(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_cache(path, cache):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def batches(values, max_items, max_chars):
    batch, size = [], 0
    for value in values:
        if batch and (len(batch) >= max_items or size + len(value) > max_chars):
            yield batch
            batch, size = [], 0
        batch.append(value)
        size += len(value)
    if batch:
        yield batch


# ----------------------------------------------------------------------------------------------------------------------
# translate
# ----------------------------------------------------------------------------------------------------------------------

def cmd_translate(args):
    inputs = [Path(p) for p in args.input]
    parsed = {p: parse_properties(p) for p in inputs}
    names = [output_name(p, args.src, "X") for p in inputs]
    if len(set(names)) != len(names):
        raise SystemExit("Pliki wejściowe mają te same nazwy, uruchom osobno dla każdego (pamięć podręczna jest wspólna).")
    unique = []
    seen = set()
    for entries in parsed.values():
        for key, value in entries:
            if key is not None and value and value not in seen:
                seen.add(value)
                unique.append(value)
    print(f"Wejście: {len(inputs)} plik(i), {sum(len(as_dict(e)) for e in parsed.values())} kluczy, "
          f"{len(unique)} unikalnych wartości.", flush=True)

    outdir = Path(args.outdir)
    cache_path = Path(args.cache) if args.cache else outdir / "translations_cache.json"
    cache = load_cache(cache_path)
    glossary = load_glossary(args.glossary)
    engine = make_engine(args)
    failed_total = 0

    for tgt in args.target:
        memo = cache.setdefault(f"{args.src}>{tgt}", {})
        missing = [v for v in unique if v not in memo]
        print(f"[{tgt}] do przetłumaczenia: {len(missing)} (w pamięci: {len(unique) - len(missing)})", flush=True)
        failed = {}
        for n, batch in enumerate(batches(missing, args.batch, args.max_chars), 1):
            items = {str(i): v for i, v in enumerate(batch, 1)}
            result = engine.translate_batch(items, args.src, tgt, glossary)
            bad = {}
            for i, source in items.items():
                issue = problems(source, result.get(i)) if isinstance(result, dict) else ["brak odpowiedzi"]
                if issue:
                    bad[i] = issue
                else:
                    memo[source] = result[i]
            for i, issue in bad.items():  # ponowienie pojedyncze z podpowiedzią
                source = items[i]
                hint = "IMPORTANT: a previous attempt failed: " + "; ".join(issue) + ". Fix this."
                again = engine.translate_batch({"1": source}, args.src, tgt, glossary, hint)
                issue2 = problems(source, again.get("1")) if isinstance(again, dict) else ["brak odpowiedzi"]
                if issue2:
                    failed[source] = issue2
                else:
                    memo[source] = again["1"]
            save_cache(cache_path, cache)
            print(f"[{tgt}] paczka {n}: razem w pamięci {len(memo)}, błędnych {len(failed)}", flush=True)
            time.sleep(args.sleep)

        for path, entries in parsed.items():
            out = outdir / output_name(path, args.src, tgt)
            write_properties(out, entries, lambda v: memo.get(v, v) if v else v)
            print(f"[{tgt}] zapisano {out}", flush=True)
        if failed:
            failed_total += len(failed)
            report = outdir / f"failed_{tgt}.txt"
            report.write_text("\n".join(f"{'; '.join(i)}\n  {s}" for s, i in failed.items()), encoding="utf-8")
            print(f"[{tgt}] UWAGA: {len(failed)} tekstów bez poprawnego tłumaczenia (zostały po angielsku), patrz {report}")
    return 3 if failed_total else 0


# ----------------------------------------------------------------------------------------------------------------------
# review
# ----------------------------------------------------------------------------------------------------------------------

def cmd_review(args):
    src_entries = parse_properties(args.source)
    cur_entries = parse_properties(args.current)
    src, cur = as_dict(src_entries), as_dict(cur_entries)
    pairs = []
    seen = set()
    for key, en in src.items():
        de = cur.get(key)
        if en and de and (en, de) not in seen:
            seen.add((en, de))
            pairs.append((en, de))
    print(f"Przegląd [{args.lang}]: {len(cur)} kluczy, {len(pairs)} unikalnych par (źródło, obecne).", flush=True)

    outdir = Path(args.outdir)
    cache_path = Path(args.cache) if args.cache else outdir / f"review_cache_{args.lang}.json"
    cache = load_cache(cache_path)
    memo = cache.setdefault("pairs", {})
    glossary = load_glossary(args.glossary)
    engine = make_engine(args)
    sep = "\u0001"
    todo = [p for p in pairs if f"{p[0]}{sep}{p[1]}" not in memo]
    print(f"Do przeglądu: {len(todo)}", flush=True)
    for n, batch in enumerate(batches([f"{a}{sep}{b}" for a, b in todo], args.batch, args.max_chars), 1):
        items = {str(i): {"en": p.split(sep)[0], "current": p.split(sep)[1]} for i, p in enumerate(batch, 1)}
        result = engine.review_batch(items, args.src, args.lang, glossary)
        for i, item in items.items():
            answer = result.get(i) if isinstance(result, dict) else None
            text = answer.get("text") if isinstance(answer, dict) else None
            note = (answer or {}).get("note", "") if isinstance(answer, dict) else ""
            if text is None or problems(item["en"], text) or tokens(item["current"]) != tokens(text):
                text, note = item["current"], "ODRZUCONE: " + (note or "niepoprawna odpowiedź")
            memo[f"{item['en']}{sep}{item['current']}"] = {"text": text, "note": note}
        save_cache(cache_path, cache)
        print(f"Paczka {n}: przejrzane {len(memo)}", flush=True)
        time.sleep(args.sleep)

    def convert_for(key):
        en, de = src.get(key), cur.get(key)
        return memo.get(f"{en}{sep}{de}", {}).get("text", de)

    out = outdir / Path(args.current).name
    changed = 0
    reviewed_entries = []
    report = []
    for key, value in cur_entries:
        if key is None:
            reviewed_entries.append((key, value))
            continue
        new = convert_for(key)
        reviewed_entries.append((key, new))
        if new != value:
            changed += 1
            note = memo.get(f"{src.get(key)}{sep}{value}", {}).get("note", "")
            report.append((key, src.get(key, ""), value, new, note))
    write_properties(out, reviewed_entries, lambda v: v)
    unique_changed = {(r[2], r[3]) for r in report}
    rep = outdir / f"review_{args.lang}_report.txt"
    rep.write_text("\n\n".join(f"{k}\n  EN : {e}\n  BYŁO: {o}\n  JEST: {n}\n  UWAGA: {note}" for k, e, o, n, note in report),
                   encoding="utf-8")
    print(f"Zmienionych kluczy: {changed} (unikalnych zmian: {len(unique_changed)}). Plik: {out}. Raport: {rep}")
    return 0


# ----------------------------------------------------------------------------------------------------------------------
# validate
# ----------------------------------------------------------------------------------------------------------------------

def cmd_validate(args):
    source = as_dict(parse_properties(args.source))
    exit_code = 0
    for target_path in args.target:
        lang = args.lang
        if not lang:
            m = re.search(r"_([a-z]{2})\.properties$", Path(target_path).name)
            lang = m.group(1) if m else None
        target = as_dict(parse_properties(target_path))
        errors, warnings = [], []
        missing = [k for k in source if k not in target]
        extra = [k for k in target if k not in source]
        if missing:
            errors.append(f"brakujące klucze ({len(missing)}): {missing[:5]}")
        if extra:
            errors.append(f"nadmiarowe klucze ({len(extra)}): {extra[:5]}")
        identical = 0
        for key, src in source.items():
            tgt = target.get(key)
            if tgt is None:
                continue
            if bool(src) != bool(tgt):
                errors.append(f"{key}: pusta/niepusta wartość nie zgadza się ze źródłem")
                continue
            if not src:
                continue
            for issue in problems(src, tgt):
                errors.append(f"{key}: {issue}")
            if lang and lang != "pl" and POLISH_RE.search(tgt):
                errors.append(f"{key}: polskie znaki w tłumaczeniu")
            if lang == "ko":
                if len(LETTER_RE.findall(strip_tokens(src))) >= 4 and not HANGUL_RE.search(tgt):
                    warnings.append(f"{key}: brak hangul")
            elif lang and HANGUL_RE.search(tgt):
                errors.append(f"{key}: znaki hangul w tłumaczeniu")
            if tgt == src and len(LETTER_RE.findall(strip_tokens(src))) >= 6:
                identical += 1
        if identical:
            warnings.append(f"{identical} wartości identycznych ze źródłem (możliwe nieprzetłumaczone)")
        status = "OK" if not errors else "BŁĘDY"
        print(f"{Path(target_path).name} [{lang}]: {status} ({len(target)} kluczy, {len(errors)} błędów, {len(warnings)} ostrzeżeń)")
        for line in errors[:15]:
            print("  ✗", line)
        if len(errors) > 15:
            print(f"  ... i {len(errors) - 15} więcej")
        for line in warnings[:5]:
            print("  !", line)
        if errors:
            exit_code = 1
    return exit_code


# ----------------------------------------------------------------------------------------------------------------------
# ping / models
# ----------------------------------------------------------------------------------------------------------------------

def cmd_ping(args):
    engine = make_engine(args)
    result = engine.translate_batch({"1": "Finding an element by primary key."}, "en", "es", {})
    print("OK:", getattr(engine, "model", "fake"), "->", result.get("1"))
    return 0


def cmd_models(args):
    for name in GeminiEngine(args.model).list_models():
        print(name)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="Tłumacz plików .properties (Gemini)")
    parser.add_argument("--engine", choices=["gemini", "fake"], default="gemini")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--glossary", help="plik glossary.json (domyślnie obok skryptu)")
    sub = parser.add_subparsers(dest="command", required=True)

    tr = sub.add_parser("translate", help="tłumaczenie plików z --src na języki --target")
    tr.add_argument("--input", action="append", required=True, help="plik źródłowy (można powtarzać)")
    tr.add_argument("--src", default="en")
    tr.add_argument("--target", nargs="+", required=True)
    tr.add_argument("--outdir", required=True)
    tr.add_argument("--cache")
    tr.add_argument("--batch", type=int, default=40)
    tr.add_argument("--max-chars", type=int, default=6000)
    tr.add_argument("--sleep", type=float, default=0.5)
    tr.set_defaults(func=cmd_translate)

    rv = sub.add_parser("review", help="przegląd istniejącego tłumaczenia względem źródła")
    rv.add_argument("--lang", required=True)
    rv.add_argument("--src", default="en")
    rv.add_argument("--source", required=True)
    rv.add_argument("--current", required=True)
    rv.add_argument("--outdir", required=True)
    rv.add_argument("--cache")
    rv.add_argument("--batch", type=int, default=25)
    rv.add_argument("--max-chars", type=int, default=6000)
    rv.add_argument("--sleep", type=float, default=0.5)
    rv.set_defaults(func=cmd_review)

    va = sub.add_parser("validate", help="kontrola plików wynikowych względem źródła")
    va.add_argument("--source", required=True)
    va.add_argument("--target", nargs="+", required=True)
    va.add_argument("--lang")
    va.set_defaults(func=cmd_validate)

    sub.add_parser("ping", help="jedno zapytanie testowe (klucz i model)").set_defaults(func=cmd_ping)
    sub.add_parser("models", help="lista dostępnych modeli").set_defaults(func=cmd_models)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
