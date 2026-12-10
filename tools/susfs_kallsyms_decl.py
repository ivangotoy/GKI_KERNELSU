"""Declare the cursor of the SUSFS symbol-hide loop in scripts/kallsyms.c when the patch does not.

SUSFS "Refactor KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS" (gki-android15-6.6 58c8f25) adds
`for (p = ksu_susfs_prefixes; *p; p++)` to is_ignored_symbol(). On 5.10 the function
already declares `const char * const *p;` above that loop; 6.6 moved the ignore lists
to mksysmap, so nothing declares p and HOSTCC scripts/kallsyms fails. Add the
declaration right after the ksu_susfs_prefixes table. A file without the loop, or one
that already declares p before it, is left unchanged; any other shape stops the build.
"""
import pathlib
import re
import sys

FUNCTION = 'static bool is_ignored_symbol(const char *name, char type)\n{\n'
TABLE = '\tstatic const char * const ksu_susfs_prefixes[] = {\n'
LOOP = '\t\tfor (p = ksu_susfs_prefixes; *p; p++)\n'
DECL = '\tconst char * const *p;\n'
DECLARED = re.compile(r'^\tconst char \* const \*p;$', re.MULTILINE)


def adapt(text):
    if LOOP not in text:
        return text
    if text.count(LOOP) != 1 or text.count(FUNCTION) != 1 or text.count(TABLE) != 1:
        raise ValueError('kallsyms.c shape changed: expected one is_ignored_symbol, one '
                         'ksu_susfs_prefixes table and one SUSFS hide loop')
    start = text.index(FUNCTION)
    end = text.index('\n}\n', start)
    table, loop = text.index(TABLE), text.index(LOOP)
    if not start < table < loop < end:
        raise ValueError('kallsyms.c shape changed: SUSFS table and loop are not inside is_ignored_symbol')
    if DECLARED.search(text, start, loop):
        return text
    if DECLARED.search(text, loop, end):
        raise ValueError('kallsyms.c shape changed: p is declared after the SUSFS hide loop')
    close = text.find('\t};\n', table, loop)
    if close < 0:
        raise ValueError('kallsyms.c shape changed: ksu_susfs_prefixes table has no end before the loop')
    at = close + len('\t};\n')
    return text[:at] + '\n' + DECL + text[at:]


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('usage: susfs_kallsyms_decl.py <scripts/kallsyms.c>')
    path = pathlib.Path(sys.argv[1])
    try:
        adapted = adapt(path.read_text())
    except ValueError as error:
        raise SystemExit(f'ERROR: {error}') from None
    path.write_text(adapted)
