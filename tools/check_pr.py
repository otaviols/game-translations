#!/usr/bin/env python3
"""Checks the translations a pull request changes and writes the report that is posted on it.

    python tools/check_pr.py <base commit> <pull request commit> <report.md>

Exit code 1 = something must be fixed before merging. It never approves anything: that a text is
technically right says nothing about what it SAYS, and every text here is spoken to players.

Confere as traduções que um pull request muda e escreve o relatório publicado nele. Código de saída
1 = há algo a consertar antes de aceitar. Ele nunca aprova nada: a frase estar tecnicamente certa não
diz nada sobre o que ela DIZ, e todo texto daqui é falado aos jogadores.

The pull request is only ever read as DATA, through git objects: nothing from it is checked out or
run. Keep it that way - the workflow runs with permission to comment, for pull requests from anyone.
"""

import json
import re
import subprocess
import sys

BUILT_IN = {"en_US", "pt_BR"}  # written together with the game's code, never here
LANG_FILE = re.compile(r"^([a-z0-9-]+)/lang/([A-Za-z0-9_]{2,20})\.json$")
PLACEHOLDER = re.compile(r"\{[^{}]*\}")
MAX_BYTES = 2 * 1024 * 1024
MAX_LISTED = 40
MAX_REPORT = 60000  # GitHub refuses comments over 65536 characters


def git(*args, ok=(0,)):
    r = subprocess.run(["git", *args], capture_output=True)
    if r.returncode not in ok:
        raise RuntimeError(f"git {args[0]}: {r.stderr.decode('utf-8', 'replace')}")
    return r


def show(text, limit=300):
    """Text from the pull request as inline code: no mentions, links or HTML can come out of it."""
    text = re.sub(r"\s+", " ", str(text)).replace("`", "'").strip()
    if len(text) > limit:
        text = text[:limit] + "..."
    return f"`{text}`" if text else "(empty / vazio)"


class BadFile(Exception):
    pass


def load(tree, path):
    """The flat {key: text} of a file in a commit or tree; None if the file is not there."""
    spec = f"{tree}:{path}"
    size = git("cat-file", "-s", spec, ok=(0, 128))
    if size.returncode != 0:
        return None
    if int(size.stdout) > MAX_BYTES:
        raise BadFile("the file is too big / o arquivo é grande demais")

    repeated = []

    def pairs(items):
        d = {}
        for k, v in items:
            if k in d:
                repeated.append(k)
            d[k] = v
        return d

    try:
        data = json.loads(git("cat-file", "blob", spec).stdout.decode("utf-8-sig"), object_pairs_hook=pairs)
    except UnicodeDecodeError:
        raise BadFile("the file is not UTF-8 / o arquivo não está em UTF-8")
    except json.JSONDecodeError as e:
        raise BadFile(f"not valid JSON, line {e.lineno}, column {e.colno}: {show(e.msg)} / "
                      f"JSON inválido na linha {e.lineno}, coluna {e.colno}")
    except (RecursionError, ValueError):
        raise BadFile("not valid JSON / JSON inválido")
    if not isinstance(data, dict):
        raise BadFile("the file must be one object, \"key\": \"text\" / o arquivo tem que ser um objeto só")
    if repeated:
        raise BadFile("repeated keys / chaves repetidas: " + ", ".join(show(k, 80) for k in repeated[:10]))
    wrong = [k for k, v in data.items() if not isinstance(v, str)]
    if wrong:
        raise BadFile("these values are not text / estes valores não são texto: "
                      + ", ".join(show(k, 80) for k in wrong[:10]))
    return data


def same_texts(base, result, path):
    """Someone who sends the whole folder from Windows changes only the line ends of the other languages."""
    try:
        return load(base, path) == load(result, path)
    except BadFile:
        return False


def older_texts(base, path):
    """{key: every text it already had}, to notice an old file sent back over a newer one."""
    seen = {}
    for commit in git("log", "--format=%H", base, "--", path).stdout.decode().split():
        try:
            data = load(commit, path) or {}
        except BadFile:
            continue
        for k, v in data.items():
            seen.setdefault(k, set()).add(v)
    return seen


def check(base, result, path, game, code):
    """Returns (blocking problems, things to look at, report lines) of one language file."""
    errors, warnings, lines = [], [], []
    if code in BUILT_IN:
        errors.append("this language is maintained with the game's code and is overwritten from there; please "
                      "send the correction as feedback inside the game / este idioma é mantido junto do código "
                      "do jogo; mande a correção como recado pelo jogo")
        return errors, warnings, lines
    try:
        new = load(result, path)
    except BadFile as e:
        return [str(e)], warnings, lines
    if new is None:
        return ["the file was removed / o arquivo foi apagado"], warnings, lines
    english = load(base, f"{game}/lang/en_US.json")
    if english is None:
        return [f"there is no game called {show(game)} here / não há um jogo com esse nome aqui"], warnings, lines
    try:
        old = load(base, path) or {}
    except BadFile:
        old = {}

    added = [k for k in new if k not in old and not k.startswith("language.")]
    changed = [k for k in new if k in old and new[k] != old[k]]
    touched = [k for k in added + changed if k in english]
    missing = [k for k in english if k not in new and not k.startswith("language.")]
    lost = [k for k in old if k in english and k not in new]

    def listed(title, keys, detail):
        if keys:
            text = f"{title}: {len(keys)}"
            for k in keys[:MAX_LISTED]:
                text += f"\n  - {show(k, 100)}{detail(k)}"
            if len(keys) > MAX_LISTED:
                text += f"\n  - ... +{len(keys) - MAX_LISTED}"
            return [text]
        return []

    if not new.get("language.name", "").strip():
        errors.append("`language.name` is missing: it is what players hear in the language list / falta o "
                      "`language.name`, o nome que os jogadores ouvem na lista de idiomas")
    credit_old, credit_new = old.get("language.translator", "").strip(), new.get("language.translator", "").strip()
    if credit_old and not credit_new:
        errors.append(f"the translator's credit was removed / o crédito do tradutor saiu: {show(credit_old)}")
    elif credit_old != credit_new and credit_old:
        warnings.append(f"the credit changes / o crédito muda: {show(credit_old)} -> {show(credit_new)}")

    errors += listed("Translated texts that would be lost / Textos já traduzidos que se perderiam", lost, lambda k: "")
    errors += listed("Empty texts / Textos vazios",
                     [k for k in touched if english[k].strip() and not new[k].strip()], lambda k: "")

    def marks(text):
        return set(PLACEHOLDER.findall(text))

    unknown = [k for k in touched if marks(new[k]) - marks(english[k])]
    errors += listed("Fields the game does not fill in (they would be spoken as written) / Campos que o jogo não "
                     "preenche (seriam falados como estão)", unknown,
                     lambda k: ": " + ", ".join(show(m, 60) for m in sorted(marks(new[k]) - marks(english[k]))))
    absent = [k for k in touched if marks(english[k]) - marks(new[k]) and new[k].strip()]
    warnings += listed("Texts without a field the English has / Textos sem um campo que o inglês tem", absent,
                       lambda k: ": " + ", ".join(show(m, 60) for m in sorted(marks(english[k]) - marks(new[k]))))

    if changed:
        history = older_texts(base, path)
        back = [k for k in changed if new[k] in history.get(k, ())]
        warnings += listed("Texts that go BACK to an older version (an old file sent again?) / Textos que VOLTAM a "
                           "uma versão antiga (arquivo velho reenviado?)", back, lambda k: "")
    warnings += listed("New texts still in English / Textos novos ainda em inglês",
                       [k for k in touched if new[k] == english[k] and len(new[k]) > 12], lambda k: "")
    warnings += listed("Keys the game does not know / Chaves que o jogo não conhece",
                       [k for k in added if k not in english], lambda k: "")

    total = len([k for k in english if not k.startswith("language.")])
    done = total - len(missing)
    lines.append(f"- Translated / Traduzidas: {done} of/de {total} ({done * 100 // max(total, 1)}%)")
    lines.append(f"- New / Novas: {len(added)}. Changed / Mudadas: {len(changed)}. "
                 f"Missing / Faltando: {len(missing)} (English is used / o jogo usa o inglês)")

    def details(title, keys, text):
        if keys:
            lines.extend(["", f"<details><summary>{title} ({len(keys)})</summary>", ""])
            lines.extend(text(k) for k in keys)
            lines.extend(["", "</details>"])

    details("Changed texts / Textos mudados", changed,
            lambda k: f"- {show(k, 100)}\n  - before / antes: {show(old[k], 600)}\n  - after / depois: {show(new[k], 600)}")
    details("Missing keys / Chaves faltando", missing, lambda k: f"- {show(k, 100)}: {show(english[k], 120)}")
    return errors, warnings, lines


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    base, head, report_path = sys.argv[1:4]
    for sha in (base, head):
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise SystemExit("not a commit: " + sha)

    out, failed = ["<!-- translation-check -->", "## Translation check / Conferência da tradução", ""], False
    # What is checked is the RESULT of merging, not the branch: a branch made last month lacks what came in
    # since, and compared directly it would seem to be deleting it.
    merge = git("merge-tree", "--write-tree", "--no-messages", base, head, ok=(0, 1))
    if merge.returncode == 1:
        failed = True
        out.append("**Conflict:** the file changed here after this copy was made. Start from the current file and "
                   "send again. / **Conflito:** o arquivo mudou aqui depois que esta cópia foi feita. Parta do "
                   "arquivo atual e envie de novo.")
    else:
        result = merge.stdout.decode().split()[0]
        paths = git("diff", "--name-only", "--no-renames", "-z", base, result).stdout.decode("utf-8", "replace")
        others, languages = [], []
        for path in filter(None, paths.split("\0")):
            m = LANG_FILE.match(path)
            if m and same_texts(base, result, path):
                continue
            if m:
                languages.append((path, m.group(1), m.group(2)))
            else:
                others.append(path)
        for path, game, code in languages:
            errors, warnings, lines = check(base, result, path, game, code)
            failed = failed or bool(errors)
            out += [f"### {show(path)}", ""]
            if errors:
                out += ["**To fix / A consertar:**", ""] + [f"- {e}" for e in errors] + [""]
            if warnings:
                out += ["**Worth a look / Vale olhar:**", ""] + [f"- {w}" for w in warnings] + [""]
            if not errors and not warnings:
                out += ["No technical problems. / Nenhum problema técnico.", ""]
            out += lines + [""]
        if not languages:
            out += ["No language file changed. / Nenhum arquivo de idioma mudou.", ""]
        if others:
            out += ["**Other files this pull request changes, not checked / Outros arquivos que este pedido muda, "
                    "não conferidos:**", ""] + [f"- {show(p)}" for p in others[:MAX_LISTED]] + [""]
    out += ["", "This only checks the format. A person still reads the texts before accepting. / Isto só confere o "
            "formato. Uma pessoa ainda lê os textos antes de aceitar."]

    text = "\n".join(out)
    if len(text) > MAX_REPORT:
        # Cut at a line break, and close what may have been left open.
        text = text[:MAX_REPORT].rsplit("\n", 1)[0] + "\n\n</details>\n\n(report cut: too long / relatório cortado)"
    with open(report_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text + "\n")
    print(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
