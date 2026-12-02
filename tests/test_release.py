#!/usr/bin/env python3
"""Cases for what the kit refuses before it builds anything, and for the batch file the kit writes itself
(--batch). Nothing here builds or runs Lean, and nothing is sent: where a case runs the kit to its end,
the fetch and the build are stand-ins and Papex is a stand-in too.

  python3 tests/test_release.py OUT_DIR [--corpus DIR] [--py39 PYTHON] [--real]

OUT_DIR    receives the small test projects (a new folder per run; nothing is deleted).
--corpus   compares the kit's TOML reader with Python's tomllib (Python 3.11 or later) on every file in DIR;
           with --py39 PYTHON the kit's reader is also run under that older Python on the same files.
--real     reads the files of this kit's own lists through `gh api` (read-only, text only) into OUT_DIR,
           checks every file against the list's SHA-256 and runs the kit's search on them. Needs `gh`.
"""

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec_ = importlib.util.spec_from_file_location("rerun", os.path.join(KIT, "rerun.py"))
rerun = importlib.util.module_from_spec(spec_)
spec_.loader.exec_module(rerun)

args = sys.argv[1:]
OUT = os.path.abspath(args[0])
CORPUS = args[args.index("--corpus") + 1] if "--corpus" in args else None
PY39 = args[args.index("--py39") + 1] if "--py39" in args else None
REAL = "--real" in args
RUN = os.path.join(OUT, "release-tests-" + time.strftime("%Y%m%dT%H%M%S") + f"-py{sys.version_info[0]}{sys.version_info[1]}")
os.makedirs(RUN)
results = []


def case(name, ok, detail):
    results.append({"case": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}"[:400])


print(f"Python {sys.version.split()[0]}; kit {KIT}; rerun.py sha256 {rerun.sha256_file(os.path.join(KIT, 'rerun.py'))}")

# ---------------------------------------------------------------------------- the TOML reader
try:
    import tomllib
except ImportError:
    tomllib = None


def mine(text):
    try:
        return rerun._Toml(text).read()
    except rerun.TomlError as e:
        return {"<refused>": str(e)}


SAME = [  # files both readers must read the same way
    ("strings with # and escapes", 'name = "a # not a comment"\nx = "q\\"uote \\\\ \\u00e9 \\t"\ny = \'lit # \\n\'\n'),
    ("dotted keys and sub-tables of array tables",
     'name = "x"\n[leanOptions]\npp.unicode.fun = true\npp.proofs = false\nautoImplicit = false\n'
     '[[lean_lib]]\nname = "A"\n[lean_lib.leanOptions]\nwarningAsError = true\n[[lean_lib]]\nname = "B"\n'),
    ("inline tables and multi-line arrays with comments",
     'leanOptions = { pp.unicode.fun = true, autoImplicit = false }\n'
     'defaultTargets = [\n  "A", # first\n  "B",\n]\n# end\n'),
    ("quoted keys, integers, header after its sub-table",
     '"name" = "x"\nmaxHeartbeats = 400000\n[a.b]\nc = -1\n[a]\nd = +0\n'),
    ("CRLF line ends", 'name = "x"\r\n[[require]]\r\nname = "mathlib"\r\n'),
]
REFUSED = [  # files the kit's reader refuses (Python's may refuse them too, or read them)
    ("multi-line string", 'name = """x"""\n'),
    ("a number with a point", "x = 1.5\n"),
    ("a date", "x = 2026-11-19\n"),
    ("a key defined twice", 'name = "a"\nname = "b"\n'),
    ("a table defined twice", "[a]\n[a]\n"),
    ("a table header over a dotted key", "a.b = 1\n[a]\n"),
    ("a trailing comma in an inline table", "x = { a = 1, }\n"),
    ("an inline table over two lines", "x = { a = 1,\n b = 2 }\n"),
    ("an escape TOML 1.0 does not have", 'x = "\\e"\n'),
    ("a string that does not end", 'x = "abc\n'),
    ("text after a value", 'x = "a" y = 1\n'),
    ("a hexadecimal number", "x = 0x10\n"),
]
for label, text in SAME:
    got = mine(text)
    want = tomllib.loads(text) if tomllib else None
    case(f"T same reading: {label}", "<refused>" not in got and (want is None or got == want),
         f"kit={got}" + ("" if want is None else f" tomllib={want}"))
for label, text in REFUSED:
    got = mine(text)
    case(f"T refused: {label}", "<refused>" in got, got.get("<refused>", got))

if CORPUS and tomllib:
    names = sorted(os.listdir(CORPUS))
    texts = {n: open(os.path.join(CORPUS, n), encoding="utf-8").read() for n in names}
    older = {}
    if PY39:
        code = ("import json,sys,importlib.util;s=importlib.util.spec_from_file_location('r',sys.argv[1]);"
                "r=importlib.util.module_from_spec(s);s.loader.exec_module(r);d=json.load(open(sys.argv[2]));"
                "out={}\nfor n,t in d.items():\n  try: out[n]=r._Toml(t).read()\n  except r.TomlError as e: out[n]={'<refused>':str(e)}\n"
                "print(json.dumps({'python':sys.version.split()[0],'tomllib':__import__('importlib').util.find_spec('tomllib') is not None,'out':out}))")
        blob = os.path.join(RUN, "corpus.json")
        with open(blob, "w") as fh:
            json.dump(texts, fh)
        p = subprocess.run([PY39, "-I", "-B", "-c", code, os.path.join(KIT, "rerun.py"), blob], capture_output=True, text=True)
        older = json.loads(p.stdout) if p.returncode == 0 else {"error": p.stderr[-500:]}
    agree, refused = 0, []
    for n in names:
        want = tomllib.loads(texts[n])
        got = mine(texts[n])
        if got == want and (not older or older.get("out", {}).get(n) == want):
            agree += 1
        else:
            refused.append(n)
    case(f"T corpus: the kit's reader and tomllib on {len(names)} real lakefile.toml files"
         + (f", and the kit's reader under Python {older.get('python')} (tomllib there: {older.get('tomllib')})" if older else ""),
         agree == len(names), f"{agree} of {len(names)} read the same; differing: {refused}")

# ---------------------------------------------------------------------------- small projects
TOOLCHAIN = "leanprover/lean4:v4.33.0"
LAKEFILE = '''name = "Demo"
version = "0.1.0"
defaultTargets = ["Demo", "Solution"]

[leanOptions]
autoImplicit = false

[[require]]
name = "mathlib"
git = "https://github.com/leanprover-community/mathlib4.git"
rev = "v4.33.0"

[[lean_lib]]
name = "Demo"

[[lean_lib]]
name = "Solution"
roots = ["Solution"]
'''
H = "0123456789abcdef0123456789abcdef01234567"


def manifest(**change):
    m = {"version": "1.2.0", "packagesDir": ".lake/packages", "name": "Demo", "lakeDir": ".lake", "fixedToolchain": False,
         "packages": [
             {"name": "mathlib", "type": "git", "url": "https://github.com/leanprover-community/mathlib4.git", "rev": H,
              "scope": "", "inherited": False, "inputRev": "v4.33.0", "configFile": "lakefile.lean",
              "manifestFile": "lake-manifest.json"},
             {"name": "batteries", "type": "git", "url": "https://github.com/leanprover-community/batteries", "rev": H,
              "scope": "leanprover-community", "inherited": True, "inputRev": "main", "configFile": "lakefile.toml",
              "manifestFile": "lake-manifest.json"},
             {"name": "Cli", "type": "git", "url": "https://github.com/leanprover/lean4-cli", "rev": H,
              "scope": "leanprover", "inherited": True, "inputRev": "v4.33.0", "configFile": "lakefile.toml",
              "manifestFile": "lake-manifest.json"}]}
    for key, value in change.items():
        if key.startswith("pkg_"):
            m["packages"][0][key[4:]] = value
        else:
            m[key] = value
    return json.dumps(m, indent=1)


FILES = {
    "Demo.lean": "import Demo.A\n",
    "Demo/A.lean": "import Mathlib.Tactic\n\ntheorem Demo.a : 1 + 1 = 2 := by norm_num\n",
    "Solution.lean": "/-! The proof. -/\nimport Demo\n\ntheorem main : 2 = 1 + 1 := Demo.a.symm\n",
}


def project(name, files=None, lakefile=LAKEFILE, man=None, toolchain=TOOLCHAIN + "\n", drop=()):
    src = os.path.join(RUN, name)
    tree = dict(FILES if files is None else files)
    for path, text in (("lakefile.toml", lakefile), ("lake-manifest.json", man or manifest()), ("lean-toolchain", toolchain)):
        if path not in drop:
            tree.setdefault(path, text)
    digests = {}
    for path, text in tree.items():
        full = os.path.join(src, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
        digests[path] = hashlib.sha256(text.encode()).hexdigest()
    return src, {"projectDir": "", "toolchain": TOOLCHAIN, "files": digests}


def check(name, expect, targets=None, **kw):
    """expect: None (nothing found) or a piece of text one finding must contain. targets: buildTargets."""
    src, spec = project(name, **kw)
    if targets is not None:
        spec["buildTargets"] = targets
    found = rerun.scan_source(src, spec)
    ok = (found == []) if expect is None else any(expect in f for f in found)
    case(name, ok, found if found else "nothing found")


def lib_with(line):
    return LAKEFILE.replace('[[lean_lib]]\nname = "Demo"\n', '[[lean_lib]]\nname = "Demo"\n' + line + "\n")


check("A1 a clean project", None)
check("A2 known Lean options (pp.unicode.fun, relaxedAutoImplicit, weak.linter.*, maxSynthPendingDepth)", None,
      lakefile=LAKEFILE.replace("autoImplicit = false\n", "pp.unicode.fun = true\nrelaxedAutoImplicit = false\n"
                                "weak.linter.mathlibStandardSet = true\nmaxSynthPendingDepth = 3\n"))
check("A3 a library's own leanOptions (warningAsError)", None,
      lakefile=LAKEFILE + '\n[lean_lib.leanOptions]\nwarningAsError = true\n')
check("A4 Mathlib named by scope only (no git address)", None,
      lakefile=LAKEFILE.replace('git = "https://github.com/leanprover-community/mathlib4.git"\n', 'scope = "leanprover-community"\n'))
check("A5 globs and a lean_exe", None,
      lakefile=lib_with('globs = ["Demo.+"]') + '\n[[lean_exe]]\nname = "x"\nroot = "Demo"\n')
check("O1 as before: #eval", "#eval", files=dict(FILES, **{"Demo/A.lean": FILES["Demo/A.lean"] + "#eval 1\n"}))
check("O2 as before: lakefile.lean", "a build file written as a program", files=dict(FILES, **{"lakefile.lean": "import Lake\n"}))
check("O3 as before: an import of a library other than Mathlib", "imports Batteries",
      files=dict(FILES, **{"Demo/A.lean": "import Batteries.Data.List\n"}))
for key, line in [("moreLeanArgs", 'moreLeanArgs = ["--load-dynlib=x.so"]'), ("weakLeanArgs", 'weakLeanArgs = ["--plugin=x.so"]'),
                  ("moreLinkArgs", 'moreLinkArgs = ["-lx"]'), ("precompileModules", "precompileModules = true"),
                  ("plugins", 'plugins = ["x"]'), ("dynlibs", 'dynlibs = ["x"]'), ("extraDepTargets", 'extraDepTargets = ["x"]')]:
    check(f"R1 lean_lib sets {key}", f"{key} is not a key the kit knows", lakefile=lib_with(line))
check("R2 package sets moreLeanArgs", "moreLeanArgs is not a key", lakefile='moreLeanArgs = ["--plugin=x.so"]\n' + LAKEFILE)
check("R3 the option debug.skipKernelTC (package)", "debug.skipKernelTC",
      lakefile=LAKEFILE.replace("autoImplicit = false\n", "debug.skipKernelTC = true\n"))
check("R3 the option debug.skipKernelTC (library, inline table)", "debug.skipKernelTC",
      lakefile=lib_with("leanOptions = { debug.skipKernelTC = true }"))
check("R3 an option set through weak. (weak.debug.skipKernelTC)", "weak.debug.skipKernelTC",
      lakefile=LAKEFILE.replace("autoImplicit = false\n", "weak.debug.skipKernelTC = true\n"))
check("R4 buildDir moved", "buildDir is not a key", lakefile='buildDir = "out"\n' + LAKEFILE)
check("R4 packagesDir moved in lakefile.toml", "packagesDir is not a key", lakefile='packagesDir = "pk"\n' + LAKEFILE)
check("R4 packagesDir moved in lake-manifest.json", "moves Lake's folders", man=manifest(packagesDir="pk"))
check("R4 lakeDir moved in lake-manifest.json", "moves Lake's folders", man=manifest(lakeDir="lk"))
check("R5 an unknown key", "unknownThing is not a key", lakefile="unknownThing = 1\n" + LAKEFILE)
check("R5 a srcDir outside the project", "srcDir leaves the project", lakefile=lib_with('srcDir = "../elsewhere"'))
check("R6 a second requirement (Comparator)", "the only requirement allowed is Mathlib",
      lakefile=LAKEFILE + '\n[[require]]\nname = "Comparator"\ngit = "https://github.com/leanprover/comparator.git"\nrev = "v4.33.0"\n')
check("R6 a requirement from a folder of the repository", "the only requirement allowed is Mathlib",
      lakefile=LAKEFILE + '\n[[require]]\nname = "vend"\npath = "vendor/vend"\n')
check("R6 Mathlib from a fork (lakefile.toml)", "Mathlib must come from leanprover-community",
      lakefile=LAKEFILE.replace("leanprover-community/mathlib4", "someone/mathlib4"))
check("R6 Mathlib from another scope", "Mathlib must come from leanprover-community",
      lakefile=LAKEFILE.replace('git = "https://github.com/leanprover-community/mathlib4.git"\n', 'scope = "someone"\n'))
check("R6 Mathlib requirement with a path", "path is not a key", lakefile=LAKEFILE.replace('rev = "v4.33.0"\n', 'rev = "v4.33.0"\npath = "m"\n'))
check("R7 Mathlib from a fork (lake-manifest.json)", "not from leanprover-community or leanprover",
      man=manifest(pkg_url="https://github.com/someone/mathlib4.git"))
check("R7 a dependency from elsewhere (lake-manifest.json)", "not from leanprover-community or leanprover",
      man=manifest(pkg_url="https://gitlab.com/leanprover-community/mathlib4.git"))
check("R7 a path package (lake-manifest.json)", "not a git repository", man=manifest(pkg_type="path", pkg_dir="./vendor"))
check("R7 a package not fixed at a commit", "not fixed at a commit", man=manifest(pkg_rev="main"))
check("R7 an unknown key in lake-manifest.json", "is not a key the kit knows", man=manifest(scripts="x"))
check("R7 no lake-manifest.json", "the project has none", drop=("lake-manifest.json",))
check("R8 a tracked file in .lake", "Lake's own folder .lake", files=dict(FILES, **{".lake/build/lib/lean/Demo.olean": "x"}))
check("R9 lean-toolchain names another version", "names another Lean version", toolchain="leanprover/lean4:v4.34.0\n")
check("R9 no lean-toolchain", "lean-toolchain: the project has none", drop=("lean-toolchain",))
check("R10 no lakefile.toml", "the project has no lakefile.toml", drop=("lakefile.toml",))
check("R10 a lakefile.toml the kit cannot read", "the kit cannot read it", lakefile='name = """Demo"""\n')
check("R11 an import written with « »", "an import the kit cannot read",
      files=dict(FILES, **{"Solution.lean": "import Demo.«A»\n"}))
check("R11 two imports on one line", "an import the kit cannot read",
      files=dict(FILES, **{"Solution.lean": "import Demo import Batteries\n"}))
check("R11 an import over two lines", "an import the kit cannot read",
      files=dict(FILES, **{"Solution.lean": "import\n  Batteries.Data.List\n"}))
check("R11 an import with a trailing dot", "an import the kit cannot read",
      files=dict(FILES, **{"Solution.lean": "import Mathlib.\n"}))

check("R12 '--' inside a string does not hide the rest of the line", "#eval",
      files=dict(FILES, **{"Demo/A.lean": FILES["Demo/A.lean"] + 'def s := "--" ++ toString (1 : Nat) #eval 1\n'}))
check("R12 '--' inside a raw string does not hide the rest of the line", "#eval",
      files=dict(FILES, **{"Demo/A.lean": FILES["Demo/A.lean"] + 'def s := r#"a"b -- "# #eval 1\n'}))
check("R12 '/-' inside a string does not hide the lines after it", "run_cmd",
      files=dict(FILES, **{"Demo/A.lean": FILES["Demo/A.lean"] + 'def s := "/-"\nrun_cmd pure ()\ndef t := "-/"\n'}))
check("A6 a character literal and primes make no false finding", None,
      files=dict(FILES, **{"Demo/A.lean": FILES["Demo/A.lean"] + "def c : Char := '\"' -- a quote\ntheorem h' : 1 = 1 := rfl\n"}))

# One module of Lean itself may be imported by its exact name: Lean.Elab.Tactic.Omega (Mathlib imports it too).
OMEGA = "Lean.Elab.Tactic.Omega"


def with_import(line, rest="theorem Demo.a : 1 + 1 = 2 := by omega\n"):
    return dict(FILES, **{"Demo/A.lean": f"import Mathlib.Tactic\n{line}\n\n{rest}"})


check(f"C1 import {OMEGA}", None, files=with_import(f"import {OMEGA}"))
check(f"C1 public import {OMEGA} in a module file", None, files=dict(FILES, **{
    "Demo/A.lean": f"module\n\npublic import Mathlib.Tactic\npublic import {OMEGA}  -- the omega tactic\n\n"
                   "public theorem Demo.a : 1 + 1 = 2 := by omega\n"}))
for label, line, expect in [
        ("a module under it", f"import {OMEGA}.Frontend", f"imports {OMEGA}.Frontend"),
        ("the module above it", "import Lean.Elab.Tactic", "imports Lean.Elab.Tactic"),
        ("another module of Lean", "import Lean.Elab.Command", "imports Lean.Elab.Command"),
        ("all of Lean", "import Lean", "imports Lean"),
        ("Std's omega", "import Std.Tactic.Omega", "imports Std.Tactic.Omega"),
        ("a longer name", f"import {OMEGA}X", f"imports {OMEGA}X"),
        ("the name with text after it", f"import {OMEGA} Mathlib", "an import the kit cannot read"),
        ("the name with a trailing dot", f"import {OMEGA}.", "an import the kit cannot read"),
        ("import all", f"import all {OMEGA}", f"imports {OMEGA}"),
        ("public import all", f"public import all {OMEGA}", f"imports {OMEGA}"),
        ("meta import", f"meta import {OMEGA}", f"imports {OMEGA}"),
        ("public meta import", f"public meta import {OMEGA}", f"imports {OMEGA}"),
        ("private import", f"private import {OMEGA}", f"imports {OMEGA}"),
        ("two imports on one line", f"import {OMEGA} import Mathlib", "an import the kit cannot read"),
        ("the name over two lines", "import\n  " + OMEGA, "an import the kit cannot read"),
        ("the name written with « »", "import Lean.Elab.Tactic.«Omega»", "an import the kit cannot read")]:
    check(f"C2 near the allowed import, refused: {label}", expect, files=with_import(line))
# Lines each word of the search must stop (the first also with the allowed import, C3). A word of FORBIDDEN
# without lines here fails F0, so a new word cannot go untested.
FORBIDDEN_SAMPLES = {
    "#eval": ["#eval 1", "#eval! 1"], "#exit": ["#exit"], "run_cmd": ["run_cmd pure ()"],
    "run_elab": ["run_elab pure ()"], "run_meta": ["run_meta pure ()"],
    "run_tac": ["example : True := by\n  run_tac pure ()\n  trivial"],
    "by_elab": ["def t : Nat := by_elab pure (toExpr 1)"], "#guard": ["#guard 1 + 1 == 2"],
    "test_extern": ["test_extern Nat.add 1 2"], "initialize": ["initialize x : Nat ← pure 1", "builtin_initialize pure ()"],
    "native_decide": ["example : 1 = 1 := by native_decide"], "+native": ["example : 1 = 1 := by decide +native"],
    "native :=": ["example : 1 = 1 := by decide (native := true)", "example : 1 = 1 := by decide (config := {native := true})"],
    "ofReduceBool": ["#check ofReduceBool"], "evalExpr": ["def e := evalExpr", "def e := evalExpr'"],
    "include_str": ['def s := include_str "/etc/hosts"'],
    "a configuration read by running code": ["derive_eval_expr_instance_using_meta_eval Foo",
                                             "declare_config_elab_legacy elabFoo Foo",
                                             "declare_command_config_elab_legacy elabFoo Foo"],
    "elab": ['elab "t" : tactic => pure ()', "elab_rules : tactic | _ => pure ()", "elab_stx_quot Foo.bar"],
    "macro": ['macro "t" : tactic => `(tactic| rfl)', "macro_rules | `(t) => `(rfl)", "local macro \"t\" : term => `(1)"],
    "syntax": ['syntax "t" : tactic'], "declare_syntax_cat": ["declare_syntax_cat c"],
    "binder_predicate": ['binder_predicate x " ≫ " y:term => `($x > $y)'], "app_delab": ["app_delab f => pure default"],
    "simproc": ["simproc s (f _) := fun _ => pure .continue", "dsimproc d (f _) := fun _ => pure .continue",
                "simproc_decl s (f _) := fun _ => pure .continue", "builtin_simproc s (f _) := fun _ => pure .continue"],
    "sevalproc": ["sevalproc s (f _) := fun _ => pure .continue"],
    "unsafe…": ["unsafe def u : Nat := 1", "def f : Nat := unsafeBaseIO (pure 1)", "def g := unsafeCast 1",
                "def h := unsafeIO (pure 1)", "def k := unsafeEIO (pure 1)", "theorem unsafety : True := trivial"],
    "extern": ['@[extern "f"] opaque f : Nat', '@[simp, extern "c_f"] opaque f : Nat', '@[ extern "f" ] opaque f : Nat',
               'attribute [extern "c_f"] f'],
    "implemented_by": ["@[implemented_by g] def f : Nat := 1", "attribute [implemented_by g] f"],
    "IO": ["def m : IO Unit := pure ()"],
    "Lean…": ["def n := Lean.Name.anonymous", "open Lean in def x := 1", "namespace Lean", "open _root_.Lean in def x := 1",
              "open Lean.Elab in def x := 1", "export Lean (Name)", "section\nopen Lean in\ndef x := 1\nend",
              "def q := LeanSearchClient.getLeanSearchQueryJson", "def leandro := Leandro.x", "open «Lean» in def x := 1"],
    "by_elabq": ["def t : Nat := by_elabq pure q(1)"], "run_tacq": ["example : True := by\n  run_tacq pure ()\n  trivial"],
    "run_conv": ["example : 1 = 1 := by\n  conv => run_conv pure ()"], "eval%": ["def e : Nat := eval% 1 + 1"],
    "#html": ["#html <b>x</b>"], "#sample": ["#sample Nat"], "plausible": ["example : 1 = 1 := by plausible"],
    "#widget": ["#widget w"], "show_panel_widgets": ["show_panel_widgets [w]"], "mk_rpc_widget%": ["def w := mk_rpc_widget% f"],
    "#leansearch": ['#leansearch "primes."', "#loogle Nat.succ", "example : True := by\n  #statesearch\n  trivial", '#search "x"'],
    "#clear_deprecations": ['#clear_deprecations "2024-01-01" "2025-01-01" really'],
    "bv_decide": ["example : True := by bv_decide", 'example : True := by bv_check "a.lrat"'],
    "Std.Async": ["def s := Std.Async.UDP.Socket.mk", "def t := Std.Internal.UV.TCP.Socket.new", "def u := Std.Http.x"],
    "Lake": ["def l := Lake.x"],
    "a library function that writes files or starts programs": [
        'def p := pickle "x" 1', "def a := getAllModulesSorted", "def b := lintModules", "def c := rewriteOneFile",
        "def d := withUnpickle", "def e := removeDeprecations", "def f := getAllFiles"],
}
case("F0 every word of the search has lines in this test", all(w in FORBIDDEN_SAMPLES for _, w in rerun.FORBIDDEN),
     [w for _, w in rerun.FORBIDDEN if w not in FORBIDDEN_SAMPLES] or "all")
for _, word in rerun.FORBIDDEN:
    lines = FORBIDDEN_SAMPLES.get(word, [])
    for n, text in enumerate(lines):
        check(f"F1 {word} stops ({n + 1}): {' | '.join(text.splitlines())[:60]}", f": {word}",
              files=dict(FILES, **{"Demo/A.lean": f"import Mathlib.Tactic\n\n{text}\n"}))
    if lines:
        check(f"C3 {word} still stops a file that imports {OMEGA}", f": {word}",
              files=with_import(f"import {OMEGA}", lines[0] + "\n"))
for label, text, word in [  # over several lines (FORBIDDEN_SPANS)
        ("linarith with a discharger", "example : True := by linarith (config := { discharger := t })", "linarith (…)"),
        ("linarith! with a discharger", "example : True := by linarith! (discharger := t)", "linarith (…)"),
        ("nlinarith, its option on the next line", "example : True := by\n  nlinarith\n    (oracle := o)", "linarith (…)"),
        ("linarith with preprocessors", "example : True := by linarith (preprocessors := [p])", "linarith (…)"),
        ("an aesop rule", "example : True := by aesop (add safe t)", "aesop (add …)"),
        ("an aesop? rule over two lines", "example : True := by\n  aesop?\n    (add unsafe 50% t)", "aesop (add …)")]:
    check(f"F2 {label}", f": {word}", files=dict(FILES, **{"Demo/A.lean": f"import Mathlib.Tactic\n\n{text}\n"}))
for label, text, attr in [  # attributes that register code (CODE_ATTRIBUTES)
        ("init", "@[init f] opaque x : Nat", "init"), ("builtin_init", "@[builtin_init f] opaque x : Nat", "builtin_init"),
        ("export", "@[export lean_f] def f := 1", "export"), ("init in an attribute command", "attribute [init f] g", "init"),
        ("tactic", "@[tactic Foo.bar] def t := 1", "tactic"), ("command_elab", "@[command_elab k] def c := 1", "command_elab"),
        ("term_elab", "@[term_elab k] def c := 1", "term_elab"), ("macro", "@[macro k] def c := 1", "macro"),
        ("delab", "@[delab app.f] def d := 1", "delab"), ("app_unexpander", "@[app_unexpander f] def u := 1", "app_unexpander"),
        ("simproc", "@[simproc] def s := 1", "simproc"), ("norm_num", "@[norm_num _ + _] def e := 1", "norm_num"),
        ("positivity", "@[positivity _ * _] def e := 1", "positivity"), ("aesop", "@[aesop safe apply] theorem t : True := trivial", "aesop"),
        ("env_linter", "@[env_linter] def l := 1", "env_linter"), ("a parser", "@[my_cat_parser] def p := 1", "my_cat_parser"),
        ("doc_role", "@[doc_role] def r := 1", "doc_role"), ("gcongr_forward", "@[gcongr_forward] def g := 1", "gcongr_forward"),
        ("expr_presenter", "@[expr_presenter] def e := 1", "expr_presenter"), ("widget_module", "@[widget_module] def w := 1", "widget_module"),
        ("tacticAnalysis", "@[tacticAnalysis] def a := 1", "tacticAnalysis"), ("second in a list", "@[simp, tactic k] def t := 1", "tactic"),
        ("in a list over two lines", "@[simp,\n  norm_num _ + _] def e := 1", "norm_num"), ("local", "@[local norm_num _] def e := 1", "norm_num"),
        ("scoped", "@[scoped tactic k] def t := 1", "tactic"), ("after a nested bracket", "@[simp ← foo, aesop safe (rule_sets := [X])] def t := 1", "aesop")]:
    check(f"F3 the attribute {label}", f": the attribute {attr}", files=dict(FILES, **{"Demo/A.lean": f"import Mathlib.Tactic\n\n{text}\n"}))
for label, text, option in [  # options a Lean file may set: the ones lakefile.toml may set
        ("debug.skipKernelTC (turns off Lean's kernel check)", "set_option debug.skipKernelTC true in\ntheorem t : True := trivial", "debug.skipKernelTC"),
        ("doc.verso (Lean code in doc comments)", "set_option doc.verso true", "doc.verso"),
        ("a trace option", "set_option trace.Meta.synthInstance true in\ntheorem t : True := trivial", "trace.Meta.synthInstance"),
        ("allowUnsafeReducibility", "set_option allowUnsafeReducibility true", "allowUnsafeReducibility"),
        ("in a tactic block", "theorem t : True := by\n  set_option debug.skipKernelTC true in\n  trivial", "debug.skipKernelTC"),
        ("its name on the next line", "set_option\n  maxHeartbeats 1 in\ntheorem t : True := trivial", "(not on this line)")]:
    check(f"F4 set_option {label}", f"sets the Lean option {option}, which the kit does not know",
          files=dict(FILES, **{"Demo/A.lean": f"import Mathlib.Tactic\n\n{text}\n"}))
check("N1 near misses that stay allowed", None, files=dict(FILES, **{"Demo/A.lean": "import Mathlib.Tactic\n\n" + "\n".join([
    "#guard_msgs in", "#check (1 : Nat)", "#guard_expr 1 = 1", "example : True := by", "  guard_target = True", "  trivial",
    "theorem elaborated_run_length_le (n : Nat) : n ≤ n := le_refl n", "def nativeSize : Nat := 1",
    "@[macro_inline] def mi (x : Nat) : Nat := x", "@[csimp] theorem cs : @id Nat = @id Nat := rfl", "@[simp] theorem s : 1 = 1 := rfl",
    "attribute [local simp] Nat.add_comm", "attribute [-simp] Nat.add_comm", "attribute [local instance] Nat.instAdd",
    "initialize_simps_projections Prod", "notation \"‖\" x \"‖\" => (x : Nat)", "infixl:65 \" +' \" => Nat.add",
    "prefix:max \"√'\" => Nat.sqrt", "export Nat (succ)", "set_option maxHeartbeats 400000 in",
    "set_option linter.style.longLine false in", "set_option pp.all true in", "example (a b : Nat) (h : a < b) : a ≤ b := by",
    "  first | omega | linarith [h] | nlinarith [h] | positivity | norm_num | decide | decide +kernel | aesop | simp -simprocs",
    "def stdMap : Std.HashMap Nat Nat := {}", "theorem Lakes_are_wet : True := trivial", "def matrixTrace := 1",
    "#find_syntax \"omega\"", "#print axioms Nat.add_comm", "#reduce 1 + 1"])}))

# What `lake build` builds: a bare `lake build` (the package's default targets), or the list's buildTargets.
check("K1 buildTargets naming the project's lean_libs and a module", None, targets=["Demo", "Solution", "Demo.A"])
check("K2 buildTargets naming no lean_lib and no module of the project", "buildTargets: cache is neither",
      targets=["Demo", "cache"])
check("K2 buildTargets naming a module of Mathlib", "buildTargets: Mathlib.Tactic is neither", targets=["Mathlib.Tactic"])

# make_spec.py: it writes nothing for a unit the kit would stop, and the same bytes as before otherwise.
# Its git calls are replaced by a stand-in that copies a local test project; nothing is fetched.
def make_spec_with(project_src, seed, out, tool):
    s = importlib.util.spec_from_file_location("make_spec_under_test", tool)
    tool_mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(tool_mod)

    def fake_git(folder, *a):
        if a[0] == "checkout":
            import shutil
            for base, _, names in os.walk(project_src):
                for n in names:
                    rel = os.path.relpath(os.path.join(base, n), project_src)
                    os.makedirs(os.path.dirname(os.path.join(folder, rel)), exist_ok=True)
                    shutil.copyfile(os.path.join(base, n), os.path.join(folder, rel))
        if a[0] == "rev-parse":
            return seed["commit"] + "\n"
        if a[0] == "ls-files":
            names = []
            for base, _, ns in os.walk(project_src):
                names += [os.path.relpath(os.path.join(base, n), project_src).replace(os.sep, "/") for n in ns]
            return "\n".join(sorted(names)) + "\n"
        return ""

    tool_mod.git = fake_git
    seed_path = out + ".seed.json"
    with open(seed_path, "w") as fh:
        json.dump(seed, fh)
    argv, sys.argv = sys.argv, ["make_spec.py", seed_path, out]
    try:
        tool_mod.main()
        return None
    except SystemExit as e:
        return str(e)
    finally:
        sys.argv = argv


SEED = {"schema": "papex-rerun-spec/v1", "system": "lean4", "title": "test", "repo": "https://github.com/x/y.git",
        "commit": "0" * 40, "projectDir": "", "toolchain": TOOLCHAIN,
        "theorems": [{"name": "main", "module": "Solution"}], "permittedAxioms": ["propext"],
        "outputs": [".lake/build/lib/lean/Solution.olean"], "diskGb": 12, "expectedSeconds": 300}
src, _ = project("M-clean")
out = os.path.join(RUN, "M-clean.spec.json")
why = make_spec_with(src, SEED, out, os.path.join(KIT, "tools", "make_spec.py"))
case("M1 make_spec.py writes a clean unit's file", why is None and os.path.exists(out), why or "written")
src, _ = project("M-refused", lakefile=lib_with('moreLeanArgs = ["--plugin=x.so"]'))
out = os.path.join(RUN, "M-refused.spec.json")
why = make_spec_with(src, SEED, out, os.path.join(KIT, "tools", "make_spec.py"))
case("M2 make_spec.py writes nothing for a unit the kit would stop", why and not os.path.exists(out), why)
OLD_TOOL = os.environ.get("PAPEX_OLD_MAKE_SPEC")  # the make_spec.py of the previous kit, to compare bytes
if OLD_TOOL:
    src, _ = project("M-compare")
    a, b = os.path.join(RUN, "M-new.spec.json"), os.path.join(RUN, "M-old.spec.json")
    make_spec_with(src, SEED, a, os.path.join(KIT, "tools", "make_spec.py"))
    make_spec_with(src, SEED, b, OLD_TOOL)
    case("M3 make_spec.py writes the same bytes as the previous kit's", open(a, "rb").read() == open(b, "rb").read(),
         hashlib.sha256(open(a, "rb").read()).hexdigest()[:16])

# ---------------------------------------------------------------------------- --batch: the batch file the kit writes
# A run an AI app took through the Papex connection comes with a batch key, the problem and the list, and no
# batch file. The kit writes that file itself from its own list files, for a list of one unit.
ERDOS, ERDOS_LIST = "erdos-problem-824", "lean-rerun-v1"
ERDOS_LIST_SHA256 = "0x1f837a1b5edcd6bd99a26e74cde4bf9b2d2c0aac8a61070a094a7b2cae8e28f2"  # the value Papex froze
BATCH_KEY = "b-0a1b2c"
# The keys of a batch file downloaded from a run's page, in their order.
DOWNLOADED_KEYS = ["schema", "problem", "list", "listSha256", "batch", "kind", "resultSchema", "units",
                   "reservedUntil", "closesAt"]


def stops(work, *args):
    """What the kit says when it stops (None: it did not stop)."""
    try:
        work(*args)
    except SystemExit as e:
        return str(e.code)
    return None


def batch_files(work_root):
    found = []
    for base, _, names in os.walk(os.path.join(work_root, "batches")):
        found += [os.path.join(base, n) for n in names]
    return found


w = os.path.join(RUN, "batch-erdos")
written = rerun.write_batch(w, BATCH_KEY, ERDOS, ERDOS_LIST)
raw = open(written, "rb").read().decode()
want = ('{"schema":"papex-shared-work-batch/v1","problem":"erdos-problem-824","list":"lean-rerun-v1",'
        f'"listSha256":"{ERDOS_LIST_SHA256}","batch":"{BATCH_KEY}","kind":"run",'
        '"resultSchema":"papex-shared-work-result/v1","units":[{"key":"erdos-824-lean","keepProof":false}]}')
case("B1 --batch writes the batch file of erdos-problem-824/lean-rerun-v1 where --key keeps Papex's",
     written == os.path.join(w, "batches", BATCH_KEY, BATCH_KEY + ".json") and raw == want,
     f"{os.path.relpath(written, RUN)}: {raw}")
for problem in sorted(os.listdir(rerun.LISTS)):
    for mname in sorted(n for n in os.listdir(os.path.join(rerun.LISTS, problem)) if n.endswith(".manifest.ndjson")):
        list_key = mname[:-len(".manifest.ndjson")]
        mpath = os.path.join(rerun.LISTS, problem, mname)
        lines = [json.loads(line) for line in open(mpath) if line.strip()]
        w = os.path.join(RUN, f"batch-{problem}-{list_key}")
        why = stops(rerun.write_batch, w, BATCH_KEY, problem, list_key)
        got = json.load(open(batch_files(w)[0])) if not why and batch_files(w) else {}
        why = why or (stops(rerun.warmup_of, got) if rerun.task_kit().is_check_list(problem, list_key, rerun.LISTS)
                      else stops(rerun.find_spec, got, lines[0]["key"]))  # the kit's own reading of a batch file
        case(f"B2 {problem}/{list_key}: written from the list's file, and the kit's reading of a batch file takes it",
             not why and len(lines) == 1 and got.get("listSha256") == "0x" + hashlib.sha256(open(mpath, "rb").read()).hexdigest()
             and got.get("kind") == lines[0]["kind"] and got.get("units") == [{"key": lines[0]["key"], "keepProof": False}],
             why or f"listSha256 {got.get('listSha256')}, unit {got.get('units')}")
read = [k for k in DOWNLOADED_KEYS[-2:] for f in ("rerun.py", "show.py", os.path.join("runner", "runner.py"))
        if k in open(os.path.join(KIT, f), encoding="utf-8").read()]
case("B3 the written file has a downloaded one's keys but reservedUntil and closesAt, which the kit and the runner never read",
     list(json.loads(want)) == DOWNLOADED_KEYS[:-2] and not read, f"keys {list(json.loads(want))}; read: {read or 'nowhere'}")

made = os.path.join(RUN, "made-up-lists")  # small lists made up for the cases that stop
UNIT_LINE = '{"key":"%s","kind":"run","expectedSeconds":300,"inputSha256":"0x%s"}\n'
for list_key, text in [("shared-v1", UNIT_LINE % ("u-1", "0" * 64) + UNIT_LINE % ("u-2", "1" * 64)), ("empty-v1", "\n"),
                       ("broken-v1", '{"key":"u-1",\n'), ("no-kind-v1", '{"key":"u-1","expectedSeconds":300}\n')]:
    os.makedirs(os.path.join(made, "demo-problem"), exist_ok=True)
    with open(os.path.join(made, "demo-problem", list_key + ".manifest.ndjson"), "w") as fh:
        fh.write(text)
real_lists, rerun.LISTS = rerun.LISTS, made
try:
    for label, args, expect in [
            ("B4 a list of more than one unit", (BATCH_KEY, "demo-problem", "shared-v1"),
             "Use the command with the key from the batch's page on papex.org, or the batch file from that page."),
            ("B4 a list of no unit", (BATCH_KEY, "demo-problem", "empty-v1"), "has 0 units"),
            ("B5 a list this kit does not have", (BATCH_KEY, "demo-problem", "lean-rerun-v9"),
             "This kit has no list demo-problem/lean-rerun-v9. Get the newest kit (git pull)"),
            ("B6 a list file the kit cannot read", (BATCH_KEY, "demo-problem", "broken-v1"), "could not be read"),
            ("B6 a unit without a kind", (BATCH_KEY, "demo-problem", "no-kind-v1"), "names a unit this kit cannot read"),
            ("B7 not a batch key", ("b-XYZ123", "demo-problem", "shared-v1"), "That is not a batch key"),
            ("B7 a batch key too long", ("b-0123456789a", "demo-problem", "shared-v1"), "That is not a batch key"),
            ("B7 not a problem's slug", (BATCH_KEY, "Demo_Problem", "shared-v1"), "--problem and --list take"),
            ("B7 a list key that leaves lists/", (BATCH_KEY, "demo-problem", "../shared-v1"), "--problem and --list take")]:
        w = os.path.join(RUN, "batch-refused")
        why = stops(rerun.write_batch, w, *args)
        case(f"{label}: stops and writes nothing", why and expect in why and not batch_files(w), why)
finally:
    rerun.LISTS = real_lists

w = os.path.join(RUN, "batch-usage")
USAGE = "--batch goes with --problem and --list, and without --key or a BATCH_FILE"
for label, argv in [("U1 --batch with --key", ["--batch", BATCH_KEY, "--problem", ERDOS, "--list", ERDOS_LIST, "--key", "swk_" + "A" * 43]),
                    ("U1 --batch with a BATCH_FILE", ["--batch", BATCH_KEY, "--problem", ERDOS, "--list", ERDOS_LIST, written]),
                    ("U2 --batch without --list", ["--batch", BATCH_KEY, "--problem", ERDOS]),
                    ("U2 --batch without --problem", ["--batch", BATCH_KEY, "--list", ERDOS_LIST]),
                    ("U3 --problem and --list without --batch", ["--problem", ERDOS, "--list", ERDOS_LIST])]:
    why = stops(rerun.main, argv + ["--plain", "--work", w])
    case(f"{label}: one usage line, nothing written", why and why.startswith(USAGE) and "\n" not in why and not batch_files(w), why)
why = stops(rerun.main, ["--docker", "--plain", "--work", w])
case("U4 no --key, no BATCH_FILE, no --batch: the usage line names the three", why and "--key KIT_KEY" in why
     and "BATCH_FILE" in why and "--batch BATCH_KEY --problem SLUG --list LIST_KEY" in why and "\n" not in why, why)


# The kit run to its end with stand-ins for the fetch and the build (nothing is built). Papex cannot be reached:
# the kit's only ways out are urlopen (downloads) and Kit (the kit routes), and both are replaced.
def run_kit(argv, kit_class=None):
    calls = []
    saved = {name: getattr(rerun, name) for name in ("fetch", "build", "free_gb", "Kit")}
    saved_open = rerun.urllib.request.urlopen

    def no_network(*a, **k):
        calls.append("urlopen")
        raise OSError("no network in the tests")

    class NoKit:
        def __init__(self, *a):
            calls.append("Kit")
            raise SystemExit("the kit tried to reach Papex")

    rerun.fetch = lambda spec, work: 1.0
    rerun.build = lambda spec, work: {"lean": "Lean (version 4.0.0, a stand-in)", "buildExit": 0, "buildSeconds": 2.0,
                                      "checkSeconds": 1.0, "axioms": {"main": ["propext"]}, "problems": [],
                                      "outputSha256": "0x" + "ab" * 32, "outputBytes": 10, "outcome": "PASS"}
    rerun.free_gb = lambda path: 999.0
    rerun.Kit = kit_class or NoKit
    rerun.urllib.request.urlopen = no_network
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = rerun.main(argv)
    except SystemExit as e:
        code = e.code
    finally:
        for name, value in saved.items():
            setattr(rerun, name, value)
        rerun.urllib.request.urlopen = saved_open
    return code, out.getvalue().split("\n"), calls


def closing(work_root, *advice):
    result = os.path.join(work_root, "batches", BATCH_KEY, BATCH_KEY + ".result.json")
    return ["", f"Result file: {result}", *advice,
            f"The work folder holds Lean and Mathlib ({work_root}). Delete it with: python3 rerun.py --clean", ""]


w1 = os.path.join(RUN, "run-batch")
code1, lines1, calls1 = run_kit(["--batch", BATCH_KEY, "--problem", ERDOS, "--list", ERDOS_LIST, "--plain", "--work", w1,
                                 "--agent-host", "Test app"])
end1 = closing(w1, "  The AI app that took the run gives the result file, exactly as it is, to the Papex connection",
               f"  (papex_prepare_shared_work_batch, batch {BATCH_KEY}), or you upload it on your run's page.",
               "  Only you send it: on that page on papex.org, choose how you are shown, and press Send.")
try:
    result1 = json.load(open(os.path.join(w1, "batches", BATCH_KEY, BATCH_KEY + ".result.json")))
except (OSError, ValueError):
    result1 = {}
case("E1 --batch runs to its end, sends nothing, and its last lines say what to do next on this path",
     code1 == 0 and lines1[-len(end1):] == end1 and not calls1 and result1.get("batch") == BATCH_KEY
     and result1.get("listSha256") == ERDOS_LIST_SHA256 and result1.get("env", {}).get("agentHost") == "Test app",
     f"exit {code1}; calls to Papex: {calls1 or 'none'}; last lines: {lines1[-len(end1):-1]}")

w2 = os.path.join(RUN, "run-batch-file")
code2, lines2, calls2 = run_kit([os.path.join(w1, "batches", BATCH_KEY, BATCH_KEY + ".json"), "--plain", "--work", w2])
end2 = closing(w2, "  Upload it on your run's page on papex.org, choose how you are shown, and send it.")
case("E2 BATCH_FILE (the file --batch wrote): the same run, and its last lines as in the published kit",
     code2 == 0 and lines2[-len(end2):] == end2 and not calls2 and lines1[:-len(end1)] == lines2[:-len(end2)],
     f"exit {code2}; calls to Papex: {calls2 or 'none'}; last lines: {lines2[-len(end2):-1]}")


class StandInPapex(rerun.Kit):
    """Papex as the kit routes answer; nothing leaves this computer."""

    def request(self, method, route, body=None, timeout=30.0):
        if route == "/batch":
            return want.encode()
        if route == "/result":
            return b'{"pagePath":"/runs/b-0a1b2c"}'
        return b"{}"


w3 = os.path.join(RUN, "run-key")
code3, lines3, calls3 = run_kit(["--key", "swk_" + "A" * 43, "--plain", "--work", w3], StandInPapex)
end3 = closing(w3, "  Sent to Papex. Go back to your run's page, choose how you are shown, and press Send.",
               "  https://papex.org/runs/b-0a1b2c")
case("E3 --key (Papex a stand-in): its first and last lines as in the published kit",
     code3 == 0 and lines3[-len(end3):] == end3 and not calls3 and lines3[:3] == [
         "With the key the kit asks Papex what to run, says when it is done, and sends the result",
         "file at the end. Nothing else leaves this computer.", ""],
     f"exit {code3}; last lines: {lines3[-len(end3):-1]}")

show_spec = importlib.util.spec_from_file_location("show", os.path.join(KIT, "show.py"))
show = importlib.util.module_from_spec(show_spec)
show_spec.loader.exec_module(show)
background = os.environ.get("PAPEX_KIT_BACKGROUND")
os.environ["PAPEX_KIT_BACKGROUND"] = "dark"  # otherwise the show asks the terminal
try:
    stage = show.Stage(stream=io.StringIO())
    stage.hear(end2[2], "advice", {})
    one = stage.after == show.clauses(end2[2].strip(), min(60, stage.width() - 10))
    stage = show.Stage(stream=io.StringIO())
    for line in end1[2:5]:
        stage.hear(line, "advice", {})
    three = " ".join(stage.after) == " ".join(line.strip() for line in end1[2:5]) and max(map(len, stage.after)) <= 60
finally:
    if background is None:
        os.environ.pop("PAPEX_KIT_BACKGROUND")
    else:
        os.environ["PAPEX_KIT_BACKGROUND"] = background
case("S1 the show's Next box: one advice line as before, the three of --batch as one text", one and three, stage.after)

# ---------------------------------------------------------------------------- warm-ups through rerun.py
# A toy warm-up (WS(2) >= 8 with {1, 2, 4, 8} and {3, 5, 6, 7}) whose "source" a stand-in serves. task.py is loaded
# once by rerun.py; it is loaded here first, before urlopen is replaced, as in a real run.
tk = rerun.task_kit()
WARM_LISTS = os.path.join(RUN, "warm-lists")
WS2, WS2_URL = b"00101110\n", "https://source.invalid/ws2.txt"
WARM_PROBLEM, WARM_SLUG = "demo-problem", "weak-schur-2-colours"
WARM_KEY = WARM_SLUG + "-check"


def make_warm():
    obj = tk.read_source("colour-digits", WS2, {"colours": 2})
    data = tk.canonical_bytes(obj)
    check = {"schema": tk.CHECK_SCHEMA, "title": "The toy 2-colour weak Schur colouring",
             "task": {"problem": WARM_PROBLEM, "slug": WARM_SLUG}, "family": "sum-free-colouring",
             "params": {"colours": 2, "weak": True},
             "checkerSha256": "0x" + tk.sha256_file(tk.family_checker("sum-free-colouring")), "score": "8",
             "bound": "WS(2) >= 8", "object": {"sha256": "0x" + tk.sha256_bytes(data), "bytes": len(data)},
             "source": {"url": WS2_URL, "sha256": "0x" + tk.sha256_bytes(WS2), "bytes": len(WS2),
                        "format": "colour-digits"},
             "credit": {"by": "a toy of the kit's tests", "on": "2026-11-27", "in": "made for these cases",
                        "url": "https://source.invalid/", "file": "served by a stand-in"}}
    text = (json.dumps(check, indent=1) + "\n").encode()
    os.makedirs(os.path.join(WARM_LISTS, WARM_PROBLEM, WARM_KEY), exist_ok=True)
    with open(os.path.join(WARM_LISTS, WARM_PROBLEM, WARM_KEY, WARM_SLUG + ".check.json"), "wb") as fh:
        fh.write(text)
    line = json.dumps({"key": WARM_SLUG, "kind": "check", "expectedSeconds": 60,
                       "inputSha256": "0x" + hashlib.sha256(text).hexdigest()}, separators=(",", ":")) + "\n"
    with open(os.path.join(WARM_LISTS, WARM_PROBLEM, WARM_KEY + ".manifest.ndjson"), "w") as fh:
        fh.write(line)
    return "0x" + hashlib.sha256(line.encode()).hexdigest(), "0x" + tk.sha256_bytes(data)


WARM_SHA, WARM_OBJECT = make_warm()
WARM_BATCH = json.dumps({"schema": "papex-shared-work-batch/v1", "problem": WARM_PROBLEM, "list": WARM_KEY,
                         "listSha256": WARM_SHA, "batch": BATCH_KEY, "kind": "check",
                         "resultSchema": "papex-shared-work-result/v1",
                         "units": [{"key": WARM_SLUG, "keepProof": False}]}, separators=(",", ":"))


class WarmPapex(rerun.Kit):
    """Papex's kit routes for a run of the toy warm-up."""
    said = []

    def request(self, method, route, body=None, timeout=30.0):
        WarmPapex.said.append((method, route, body))
        if route == "/batch":
            return WARM_BATCH.encode()
        if route == "/result":
            return b'{"pagePath":"/runs/b-0a1b2c"}'
        return b"{}"


def run_warm(argv, files=None, kit_class=None):
    """rerun.main on the toy warm-up list: the source a stand-in, no Docker, no build, no Kit unless given."""
    calls, files = [], ({WS2_URL: WS2} if files is None else files)
    saved = {name: getattr(rerun, name) for name in ("LISTS", "Kit", "docker_run", "fetch", "build")}
    saved_open = rerun.urllib.request.urlopen

    def serve(request, timeout=None):
        url = getattr(request, "full_url", request)
        calls.append(url)
        if url in files:
            return io.BytesIO(files[url])
        raise OSError("no network in the tests")

    def never(*a, **k):
        calls.append("docker, fetch or build")
        raise SystemExit("a warm-up must not build")

    class NoKit:
        def __init__(self, *a):
            calls.append("Kit")
            raise SystemExit("the kit tried to reach Papex")

    rerun.LISTS, rerun.Kit = WARM_LISTS, kit_class or NoKit
    rerun.docker_run = rerun.fetch = rerun.build = never
    rerun.urllib.request.urlopen = serve
    WarmPapex.said = []
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = rerun.main(argv)
    except SystemExit as e:
        code = e.code
    finally:
        for name, value in saved.items():
            setattr(rerun, name, value)
        rerun.urllib.request.urlopen = saved_open
    return code, out.getvalue().split("\n"), calls


def warm_result(work_root):
    try:
        return json.load(open(os.path.join(work_root, "batches", BATCH_KEY, BATCH_KEY + ".result.json")))
    except (OSError, ValueError):
        return {}


RERUN_SHA = "0x" + hashlib.sha256(open(os.path.join(KIT, "rerun.py"), "rb").read()).hexdigest()
TASK_SHA = "0x" + hashlib.sha256(open(os.path.join(KIT, "task.py"), "rb").read()).hexdigest()
ww1 = os.path.join(RUN, "warm-batch")
code, lines, calls = run_warm(["--batch", BATCH_KEY, "--problem", WARM_PROBLEM, "--list", WARM_KEY, "--plain", "--work",
                               ww1, "--agent-host", "Test app"])
r1 = warm_result(ww1)
tools = [(t.get("name"), t.get("sourceSha256")) for t in r1.get("env", {}).get("tools", [])]
u1 = (r1.get("units") or [{}])[0]
case("WR1 rerun.py --batch on a warm-up list: task.py checks the pinned object (one download, no build, no Docker, "
     "nothing sent) and writes the result file, naming both kits",
     code == 0 and calls == [WS2_URL] and r1.get("listSha256") == WARM_SHA and u1.get("key") == WARM_SLUG
     and u1.get("proof", {}).get("sha256") == WARM_OBJECT and u1.get("extra", {}).get("score") == "8"
     and tools[1:] == [("papex-task-kit", TASK_SHA), ("papex-rerun-kit", RERUN_SHA)]
     and "Passes the checker with 8, as the list says: WS(2) >= 8." in lines
     and "  (papex_prepare_shared_work_batch, batch b-0a1b2c), or you upload it on your run's page." in lines
     and lines[-2] == "Next, the open task itself (new work): python3 task.py show weak-schur-2-colours",
     f"exit {code}; calls {calls}; tools {tools}; last {lines[-3:-1]}")
ww2 = os.path.join(RUN, "warm-file")
code, lines, calls = run_warm([os.path.join(ww1, "batches", BATCH_KEY, BATCH_KEY + ".json"), "--plain", "--work", ww2])
case("WR2 BATCH_FILE of a warm-up list: the same check, the advice to upload the result file",
     code == 0 and calls == [WS2_URL] and warm_result(ww2).get("units", [{}])[0].get("proof") == u1.get("proof")
     and "  Upload it on your run's page on papex.org, choose how you are shown, and send it." in lines,
     f"exit {code}; calls {calls}")
ww3 = os.path.join(RUN, "warm-key")
code, lines, calls = run_warm(["--key", "swk_" + "A" * 43, "--plain", "--work", ww3, "--docker"], kit_class=WarmPapex)
put = [s for s in WarmPapex.said if s[1] == "/result"]
progress = [json.loads(s[2]) for s in WarmPapex.said if s[1] == "/progress"]
case("WR3 --key on a warm-up list (and --docker, which it says it does not need): the result file is sent to the run's "
     "page exactly as written, with progress 0 then 1; no Docker, no build",
     code == 0 and calls == [WS2_URL] and len(put) == 1
     and put[0][2] == open(os.path.join(ww3, "batches", BATCH_KEY, BATCH_KEY + ".result.json"), "rb").read()
     and progress == [{"done": 0}, {"done": 1}] and any(l.startswith("--docker is not needed here") for l in lines)
     and "  Sent to Papex. Go back to your run's page, choose how you are shown, and press Send." in lines,
     f"exit {code}; calls {calls}; progress {progress}; sent {len(put)}")
stale = os.path.join(RUN, "warm-stale.json")
with open(stale, "w") as fh:
    fh.write(WARM_BATCH.replace(WARM_SHA, "0x" + "0" * 64))
ww4 = os.path.join(RUN, "warm-stale")
code, lines, calls = run_warm([stale, "--plain", "--work", ww4])
case("WR4 a batch file of a warm-up list that Papex froze with another manifest: stops before anything is downloaded",
     isinstance(code, str) and "is not the one Papex froze" in code and not calls and not warm_result(ww4), code)
ww5 = os.path.join(RUN, "warm-changed")
code, lines, calls = run_warm(["--key", "swk_" + "A" * 43, "--plain", "--work", ww5], files={WS2_URL: b"00101111\n"},
                              kit_class=WarmPapex)
case("WR5 the file at the source changed: nothing is checked, no result file is written or sent",
     isinstance(code, str) and code.startswith("Nothing was checked") and not warm_result(ww5)
     and not [s for s in WarmPapex.said if s[1] == "/result"], code)

# ---------------------------------------------------------------------------- buildTargets: what `lake build` builds
# Lake builds nothing on a bare `lake build` when lakefile.toml names no defaultTargets; a list's file can then name
# the targets. A file without the field gets the bare `lake build`, as before.
SPEC_PATH = os.path.join(KIT, "lists", ERDOS, ERDOS_LIST, "erdos-824-lean.spec.json")
base_spec = json.load(open(SPEC_PATH))
for label, targets, ok in [
        ("library names", ["Solution", "Challenge", "ReleaseAudit"], True), ("a module name", ["Gallai.Foundations.Parity"], True),
        ("8 names", [f"T{n}" for n in range(8)], True), ("a flag", ["--help"], False), ("a path", ["Gallai/Foundations/Parity.lean"], False),
        ("a path up", ["../Solution"], False), ("a module with +", ["+Solution"], False), ("another package's target", ["@mathlib/Mathlib"], False),
        ("a facet", ["Solution:olean"], False), ("9 names", [f"T{n}" for n in range(9)], False), ("an empty list", [], False),
        ("not a list", "Solution", False), ("not texts", [1], False), ("null", None, False)]:
    why = stops(rerun.check_spec, dict(base_spec, buildTargets=targets), SPEC_PATH)
    case(f"K3 buildTargets: {label} {'taken' if ok else 'refused'}",
         why is None if ok else (why and "buildTargets must be a list of 1 to 8 names" in why), why or "taken")

ran = {}


def build_with_stand_ins(spec, name):
    """rerun.build() with stand-ins for the tools: returns the command it ran for the build (nothing is built)."""
    work = os.path.join(RUN, "build-" + name)
    os.makedirs(os.path.join(work, "src"), exist_ok=True)
    saved = rerun.run, rerun.output_of

    def run_stand_in(cmd, cwd, env, log, label):
        ran[name] = cmd
        with open(log, "ab") as fh:
            fh.write(b"a stand-in build\n")
        return 1, 0.1

    rerun.run, rerun.output_of = run_stand_in, lambda cmd, cwd, env: (0, "Lean (version 4.0.0, a stand-in)")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rerun.build(spec, work)
    finally:
        rerun.run, rerun.output_of = saved
    return ran[name]


builds = []
for base, _, names in sorted(os.walk(os.path.join(KIT, "lists"))):
    for n in sorted(names):
        if n.endswith(".spec.json"):
            spec = json.load(open(os.path.join(base, n)))
            builds.append((n, spec.get("buildTargets"), build_with_stand_ins(spec, n) == ["lake", "build", *spec.get("buildTargets", [])]))
case("K4 each list file of this kit: lake build and its buildTargets; without them the bare `lake build`, as before",
     builds and all(ok for _, _, ok in builds), [f"{n}: {t or 'bare'}" for n, t, _ in builds])
cmd = build_with_stand_ins(dict(base_spec, buildTargets=["Solution", "Challenge"]), "targets")
case("K5 a list file with buildTargets: lake build and those targets, nothing else",
     cmd == ["lake", "build", "Solution", "Challenge"] == rerun.build_command(dict(base_spec, buildTargets=["Solution", "Challenge"])),
     cmd)

src, _ = project("M-targets")
out = os.path.join(RUN, "M-targets.spec.json")
why = make_spec_with(src, dict(SEED, buildTargets=["Solution", "Demo.A"]), out, os.path.join(KIT, "tools", "make_spec.py"))
written_spec = json.load(open(out)) if os.path.exists(out) else {}
case("M4 make_spec.py carries buildTargets from the seed into the unit's file", why is None
     and written_spec.get("buildTargets") == ["Solution", "Demo.A"], why or written_spec.get("buildTargets"))
for label, targets, expect in [("a flag", ["--help"], "buildTargets must be a list"),
                               ("a target not of the project", ["Solution", "cache"], "buildTargets: cache is neither")]:
    out = os.path.join(RUN, f"M-targets-refused-{len(targets)}.spec.json")
    why = make_spec_with(src, dict(SEED, buildTargets=targets), out, os.path.join(KIT, "tools", "make_spec.py"))
    case(f"M5 make_spec.py writes nothing for buildTargets with {label}", why and expect in why and not os.path.exists(out), why)

# ---------------------------------------------------------------------------- the runner as a hosted task
# runner/render_task.py runs `runner.py --post` once and sums up what it printed. Papex is a stand-in: urlopen is
# replaced, so no request leaves this computer, and the runner's own Api reads the queue and posts. The sent runs
# are built from this kit's list files, their results shaped as a real kit result.
task_spec = importlib.util.spec_from_file_location("render_task", os.path.join(KIT, "runner", "render_task.py"))
render_task = importlib.util.module_from_spec(task_spec)
task_spec.loader.exec_module(render_task)
case("H0 runner/render_task.py loads without the Render SDK", "render" not in sys.modules and callable(render_task.decide_queue),
     f"render in sys.modules: {'render' in sys.modules}")

TOKEN_ENV, API_ENV = render_task.runner.TOKEN_ENV, render_task.API_ENV
TASK_TOKEN = "made-up-runner-token-for-the-tests"  # the stand-in checks it is sent; it is never in a summary or a failure
RELEASED_KIT = "0xe987ae1ea2b97e615b843705ab3ccc1c39bc60d968332b89ae2c1bf34af9f347"  # an earlier release, in runner/kits.sha256
COLLATZ = "collatz-conjecture"
QUEUE = "/api/admin/shared-work/batches?state=SUBMITTED&page=0&size=100"


def sent_run(batch_key, problem, list_key, outcome="PASS", kit=RELEASED_KIT, list_sha256=None):
    """The runner's view of a sent run of a list of one unit."""
    folder = os.path.join(KIT, "lists", problem)
    mpath = os.path.join(folder, list_key + ".manifest.ndjson")
    line = json.loads(open(mpath).readline())
    spec = json.load(open(os.path.join(folder, list_key, line["key"] + ".spec.json")))
    try:
        proof = json.load(open(os.path.join(folder, list_key, line["key"] + ".reference.json")))["outputSha256"]
    except OSError:
        proof = "0x" + "cd" * 32
    version = spec["toolchain"].split(":v")[-1]
    list_sha256 = list_sha256 or "0x" + hashlib.sha256(open(mpath, "rb").read()).hexdigest()
    result = {"schema": "papex-shared-work-result/v1", "problem": problem, "list": list_key, "listSha256": list_sha256,
              "batch": batch_key,
              "env": {"os": "macOS-27.2.1-arm64-arm-64bit-Mach-O", "cpu": "Apple M5", "agentHost": "Claude Code",
                      "tools": [{"name": "lean", "version": f"Lean (version {version}, aarch64-unknown-linux-gnu, commit "},
                                {"name": "elan", "version": "v4.4.0"},
                                {"name": "papex-rerun-kit", "version": "1", "sourceSha256": kit}]},
              "units": [{"key": line["key"], "outcome": outcome, "seconds": 38.4, "proof": {"sha256": proof, "bytes": 3795080},
                         "checks": [{"tool": "lake build", "result": "passed" if outcome == "PASS" else "failed"},
                                    {"tool": "#print axioms", "result": "permitted"}],
                         "extra": {"spec": line["inputSha256"], "commit": spec["commit"], "mode": "docker",
                                   "axioms": {t["name"]: list(spec["permittedAxioms"]) for t in spec["theorems"]},
                                   "buildSeconds": 6.0, "checkSeconds": 32.4, "fetchSeconds": 0.1, "problems": []}}]}
    return {"batchKey": batch_key, "state": "SUBMITTED", "list": {"sha256": list_sha256}, "units": [{"key": line["key"]}],
            "resultText": json.dumps(result)}


def hosted_task(queue, env, errors=None, page_size=100):
    """decide_queue() against a stand-in Papex. errors: {(method, path): (status, body)} answered as HTTP errors.
    Returns (the summary, or the failure's message; the requests, with whether the token was sent)."""
    requests, views = [], {v["batchKey"]: v for v in queue}
    pages = [queue[i:i + page_size] for i in range(0, len(queue), page_size)] or [[]]

    def urlopen(request, timeout=None):
        parts = urllib.parse.urlsplit(request.full_url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        body = json.loads(request.data) if request.data else None
        requests.append({"api": f"{parts.scheme}://{parts.netloc}", "method": request.get_method(), "path": path,
                         "body": body, "tokenSent": request.get_header("X-papex-runner-token") == TASK_TOKEN})
        if (request.get_method(), path) in (errors or {}):
            status, text = errors[(request.get_method(), path)]
            raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(text.encode()))
        if parts.path == "/api/admin/shared-work/batches":
            page = int(urllib.parse.parse_qs(parts.query)["page"][0])
            answer = {"content": [{"batchKey": v["batchKey"]} for v in pages[page]], "totalPages": len(pages)}
        else:
            answer = views[parts.path.rsplit("/", 1)[1]] if request.get_method() == "GET" else {}
        return io.BytesIO(json.dumps(answer).encode())

    saved_env = {k: os.environ.get(k) for k in (TOKEN_ENV, API_ENV)}
    saved_open = render_task.runner.urllib.request.urlopen
    for key in saved_env:
        if key in env:
            os.environ[key] = env[key]
        else:
            os.environ.pop(key, None)
    render_task.runner.urllib.request.urlopen = urlopen
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            got = render_task.decide_queue()
    except render_task.RunnerFailed as failure:
        got = str(failure)
    finally:
        render_task.runner.urllib.request.urlopen = saved_open
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return got, requests


def posts(requests):
    return [r for r in requests if r["method"] == "POST"]


WITH_TOKEN = {TOKEN_ENV: TASK_TOKEN}
OTHER_API = dict(WITH_TOKEN, **{API_ENV: "https://papex.invalid"})
NOTHING = {"lines": [], "accepted": 0, "rejected": 0, "skipped": 0, "alert": False, "exitCode": 0}


def nothing_line(seen):
    """The line the runner prints when it decided nothing, so that a hosted log shows it ran."""
    return (f"nothing waiting: {seen} sent runs in the queue, none to decide; read {len(render_task.runner.known_lists())} "
            f"re-run lists and {len(render_task.runner.known_tasks()['bySlug'])} task folders of this kit")

got, reqs = hosted_task([], WITH_TOKEN)
case("H1 an empty queue: nothing decided (one line says so), one read of the queue at https://api.papex.org (no "
     "PAPEX_API), the token sent",
     got == dict(NOTHING, lines=[nothing_line(0)]) and [(r["api"], r["method"], r["path"], r["tokenSent"]) for r in reqs]
     == [("https://api.papex.org", "GET", QUEUE, True)], f"{got}; requests {[(r['api'], r['method'], r['path']) for r in reqs]}")

got, reqs = hosted_task([sent_run("b-7f3a21", ERDOS, ERDOS_LIST)], OTHER_API)
verdict = (posts(reqs) or [{}])[0]
case("H2 one run accepted: the summary, one decision posted with expectedState SUBMITTED, every request to PAPEX_API",
     got == dict(NOTHING, lines=["b-7f3a21: ACCEPTED "], accepted=1) and json.loads(json.dumps(got)) == got
     and len(posts(reqs)) == 1 and verdict.get("path") == "/api/admin/shared-work/batches/b-7f3a21/verdict"
     and verdict["body"]["outcome"] == "ACCEPTED" and verdict["body"]["expectedState"] == "SUBMITTED"
     and [u["verdict"] for u in verdict["body"]["units"]] == ["ACCEPTED"]
     and "same fingerprint" in verdict["body"]["summaryText"]
     and {r["api"] for r in reqs} == {"https://papex.invalid"} and all(r["tokenSent"] for r in reqs),
     f"returns {json.dumps(got)}")

got, reqs = hosted_task([sent_run("b-7f3a22", COLLATZ, "lean-rerun-first-passage-v1", kit="0x" + "0" * 64)], WITH_TOKEN)
case("H3 one run rejected (a kit that was never released)",
     got == dict(NOTHING, lines=["b-7f3a22: REJECTED TOOL_NOT_ALLOWED"], rejected=1)
     and [(p["body"]["outcome"], p["body"]["reasonCode"]) for p in posts(reqs)] == [("REJECTED", "TOOL_NOT_ALLOWED")], got)

got, reqs = hosted_task([sent_run("b-7f3a23", ERDOS, ERDOS_LIST, list_sha256="0x" + "1" * 64)], WITH_TOKEN)
case("H4 a run of a list that is not of this kit: skipped, nothing posted",
     got == dict(NOTHING, lines=["b-7f3a23 SUBMITTED: not a list of this kit", nothing_line(1)], skipped=1)
     and not posts(reqs), got)

got, reqs = hosted_task([sent_run("b-7f3a24", COLLATZ, "lean-rerun-first-passage-v2", outcome="FAIL")], WITH_TOKEN)
case("H5 a run reported as a failed build: rejected, and the ALERT is in the summary",
     got == dict(NOTHING, lines=["ALERT b-7f3a24: a build is reported as failed. Look at this run and the list.",
                                 "b-7f3a24: REJECTED OUTCOME_UNEXPECTED"], rejected=1, alert=True)
     and [p["body"]["reasonCode"] for p in posts(reqs)] == ["OUTCOME_UNEXPECTED"], got)

mixed = [sent_run("b-7f3a21", ERDOS, ERDOS_LIST), sent_run("b-7f3a22", COLLATZ, "lean-rerun-first-passage-v1", kit="0x" + "0" * 64),
         sent_run("b-7f3a23", ERDOS, ERDOS_LIST, list_sha256="0x" + "1" * 64),
         sent_run("b-7f3a24", COLLATZ, "lean-rerun-first-passage-v2", outcome="FAIL")]
got, reqs = hosted_task(mixed, WITH_TOKEN, page_size=2)
case("H6 the four in one queue over two pages: counted once each",
     isinstance(got, dict) and (got["accepted"], got["rejected"], got["skipped"], got["alert"], len(got["lines"])) == (1, 2, 1, True, 5)
     and len(posts(reqs)) == 3 and [r["path"] for r in reqs if "?" in r["path"]] == [QUEUE, QUEUE.replace("page=0", "page=1")],
     got)

answer = '{"code":"RUNNER_TOKEN_INVALID","message":"no runner has the token %s"}' % TASK_TOKEN
got, reqs = hosted_task(mixed, WITH_TOKEN, errors={("GET", QUEUE): (401, answer)})
case("H7 Papex answers with an error: the task fails with the runner's message, and the token is not in it",
     isinstance(got, str) and got.startswith(f"The runner stopped: GET {QUEUE} answered 401: ")
     and TASK_TOKEN not in got and "[token]" in got and not posts(reqs), got)

got, reqs = hosted_task(mixed[:2], WITH_TOKEN, errors={("POST", "/api/admin/shared-work/batches/b-7f3a21/verdict"): (
    409, '{"code":"SHARED_WORK_BATCH_STATE","message":"The batch is ACCEPTED, which does not allow this"}')})
case("H8 a run another task decided first (409): not sent again, an ALERT names it (not counted as accepted), and "
     "the next run in the queue is still decided",
     isinstance(got, dict) and got["accepted"] == 0 and got["rejected"] == 1 and got["alert"]
     and got["lines"][0].startswith("ALERT b-7f3a21: not decided in this run (POST /api/admin/shared-work/batches/"
                                    "b-7f3a21/verdict answered 409")
     and "b-7f3a22: REJECTED TOOL_NOT_ALLOWED" in got["lines"] and len(posts(reqs)) == 2, got)

saved_pause, render_task.runner.RETRY_PAUSE = render_task.runner.RETRY_PAUSE, 0
try:
    got, reqs = hosted_task(mixed[:2], WITH_TOKEN, errors={("POST", "/api/admin/shared-work/batches/b-7f3a21/verdict"): (
        500, '{"code":"INTERNAL_ERROR","message":"made-up-runner-token-for-the-tests broke"}')})
finally:
    render_task.runner.RETRY_PAUSE = saved_pause
tries = [r for r in posts(reqs) if r["path"].endswith("/b-7f3a21/verdict")]
case(f"H10 Papex answers 500 to one run's verdict: sent {render_task.runner.VERDICT_TRIES} times with the same body, then "
     "an ALERT (the token not in it); the next run is decided and the task does not fail",
     isinstance(got, dict) and len(tries) == render_task.runner.VERDICT_TRIES
     and len({json.dumps(r["body"], sort_keys=True) for r in tries}) == 1
     and got["accepted"] == 0 and got["rejected"] == 1 and got["alert"] and TASK_TOKEN not in json.dumps(got)
     and any(l.startswith("ALERT b-7f3a21: not decided in this run") for l in got["lines"]), got)

broken = dict(sent_run("b-7f3a25", ERDOS, ERDOS_LIST), resultText="[1, 2")
got, reqs = hosted_task([broken, sent_run("b-7f3a26", ERDOS, ERDOS_LIST)], WITH_TOKEN)
case("H11 a re-run list's run whose result is not JSON: an ALERT names it, and the next run is still decided",
     isinstance(got, dict) and got["accepted"] == 1 and got["alert"]
     and any(l.startswith("ALERT b-7f3a25: not decided in this run") for l in got["lines"]), got)

got, reqs = hosted_task(mixed, {})
case("H9 no token: the task fails before any request", got == f"The runner stopped: Set {TOKEN_ENV}." and not reqs, got)

# ---------------------------------------------------------------------------- the kit's own lists
if REAL:
    def gh(path):
        p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
        if p.returncode != 0:
            raise SystemExit(f"gh api {path}: {p.stderr[:200]}")
        return json.loads(p.stdout)

    cache = os.path.join(OUT, "release-tests-blobs")
    os.makedirs(cache, exist_ok=True)
    for problem in sorted(os.listdir(os.path.join(KIT, "lists"))):
        folder = os.path.join(KIT, "lists", problem)
        for mname in sorted(n for n in os.listdir(folder) if n.endswith(".manifest.ndjson")):
            list_key = mname[:-len(".manifest.ndjson")]
            for line in open(os.path.join(folder, mname)):
                if not line.strip():
                    continue
                entry = json.loads(line)
                spec_path = os.path.join(folder, list_key, entry["key"] + ".spec.json")
                if not os.path.isfile(spec_path):  # a warm-up's: below
                    continue
                raw = open(spec_path, "rb").read()
                spec = json.loads(raw)
                same_line = "0x" + hashlib.sha256(raw).hexdigest() == entry["inputSha256"]
                repo = spec["repo"][len("https://github.com/"):-len(".git")]
                tree = gh(f"repos/{repo}/git/trees/{spec['commit']}?recursive=1")
                pre = (spec["projectDir"] + "/") if spec["projectDir"] else ""
                blobs = {e["path"]: e["sha"] for e in tree["tree"] if e["type"] == "blob" and e["path"].startswith(pre)}
                same_files = not tree.get("truncated") and set(blobs) == set(spec["files"])
                src = os.path.join(RUN, "real-" + entry["key"])
                mismatched = []
                for path, digest in spec["files"].items():
                    cached = os.path.join(cache, blobs.get(path, "missing"))
                    if not os.path.exists(cached):
                        data = base64.b64decode(gh(f"repos/{repo}/git/blobs/{blobs[path]}")["content"])
                        with open(cached, "wb") as fh:
                            fh.write(data)
                    data = open(cached, "rb").read()
                    if hashlib.sha256(data).hexdigest() != digest:
                        mismatched.append(path)
                    os.makedirs(os.path.dirname(os.path.join(src, path)), exist_ok=True)
                    with open(os.path.join(src, path), "wb") as fh:
                        fh.write(data)
                found = rerun.scan_source(src, spec)
                case(f"L {problem}/{list_key}/{entry['key']}: {repo} at {spec['commit'][:12]}",
                     same_line and same_files and not mismatched and found == [],
                     f"list file matches its manifest line: {same_line}; the commit's files are the list's files: "
                     f"{same_files} ({len(spec['files'])}); SHA-256 mismatches: {mismatched}; kit's search: "
                     f"{found if found else 'nothing found'}")

    tk_real = rerun.task_kit()
    warmups, broken = tk_real.check_lists()
    for e in warmups:  # each downloaded from its source, 3 s apart, and checked as a person's kit checks it
        time.sleep(3)
        try:
            _, data = tk_real.pinned_object(e["check"])
            run = tk_real.run_check(e, data)
            got = (run.status, run.score, round(run.seconds, 2))
        except tk_real.CheckError as err:
            got = ("not downloaded", str(err), 0)
        case(f"L {e['problem']}/{e['list']}: {e['check']['source']['url'][:90]}",
             got[0] == "passed" and got[1] == e["check"]["score"],
             f"downloaded and matched (SHA-256 of the file and of the object); the checker: {got}")
    case("L the warm-ups of lists/ all load", len(warmups) == 3 and not broken, broken or len(warmups))

passed = sum(r["ok"] for r in results)
print(f"\n{passed} of {len(results)} cases as expected (Python {sys.version.split()[0]}). Projects in {RUN}")
with open(os.path.join(RUN, "results.json"), "w") as fh:
    json.dump(results, fh, indent=1, ensure_ascii=False)
sys.exit(0 if passed == len(results) else 1)
