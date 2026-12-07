// Pure helpers for the repo checker (check.mjs and worker.mjs), kept apart so tests/site/check-logic.test.mjs can run
// them under node with no DOM. Nothing here touches the network.

export const PLATFORMS = [
  ["linux-x86_64", "Linux x86_64"],
  ["linux-aarch64", "Linux ARM64"],
  ["musl-x86_64", "Alpine x86_64"],
  ["musl-aarch64", "Alpine ARM64"],
  ["macos-arm64", "macOS Apple silicon"],
  ["macos-x86_64", "macOS Intel"],
  ["win-amd64", "Windows x64"],
  ["win-arm64", "Windows on ARM"],
];
export const PYTHONS = ["3.13", "3.14", "3.15", "3.14t", "3.15t"];
// The newest Python the page checks (not free-threaded): the "+ Python 3.15" shortcut's and the share card's.
export const NEWEST_PYTHON = PYTHONS.filter((v) => !v.endsWith("t")).at(-1);
export const GAP = new Set(["source", "missing", "unknown"]);

const NAME = /^[A-Za-z0-9_.-]{1,100}$/;

// A branch, tag or commit as it can appear in a raw.githubusercontent.com path: no "..", empty or "." segment, so
// the URL can't be normalised into another repo's.
export function validRef(ref) {
  return /^[A-Za-z0-9._\/-]{1,200}$/.test(ref) && ref.split("/").every((p) => p && p !== "." && p !== "..");
}

// "owner/name", a github.com URL (with /tree/REF/DIR or /blob/REF/FILE), or an SSH remote, to {owner, name, ref, dir, file}.
// ref, dir and file are null when the input doesn't name them. Returns null for anything else.
export function parseRepo(input) {
  let s = String(input ?? "").trim();
  if (!s || s.length > 500) return null;
  s = s.replace(/^git@github\.com:/i, "github.com/");
  s = s.replace(/^(https?:\/\/)?(www\.)?github\.com\//i, "");
  s = s.replace(/[?#].*$/, "").replace(/\/+$/, "");
  const parts = s.split("/");
  if (parts.length < 2) return null;
  const owner = parts[0];
  const name = parts[1].replace(/\.git$/i, "");
  // GitHub user and org names have no dots, so "gitlab.com/owner/project" is another host, not a GitHub owner.
  if (!NAME.test(owner) || !NAME.test(name) || owner.includes(".") || name === "." || name === "..") return null;
  let ref = null;
  let dir = null;
  let file = null;
  if ((parts[2] === "tree" || parts[2] === "blob") && parts[3]) {
    ref = decodeURIComponent(parts[3]);
    const rest = parts.slice(4).map(decodeURIComponent);
    if (parts[2] === "blob") {
      file = rest.length ? rest.join("/") : null;
      rest.pop(); // a file: its folder
    }
    dir = rest.length ? rest.join("/") : null;
  }
  if (ref !== null && !validRef(ref)) return null;
  if (dir !== null && (dir.split("/").some((p) => p === ".." || p === "") || dir.length > 300)) return null;
  if (file !== null && (file.split("/").some((p) => p === ".." || p === "") || file.length > 300)) return null;
  return { owner, name, ref, dir, file };
}

// The raw.githubusercontent.com URL of a file in the repo, each path segment encoded.
export function rawUrl(repo, ref, path) {
  const enc = (p) => p.split("/").map(encodeURIComponent).join("/");
  return `https://raw.githubusercontent.com/${repo.owner}/${repo.name}/${enc(ref)}/${enc(path)}`;
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const pickFields = (value, fields) => isObject(value)
  ? Object.fromEntries(fields.filter((key) => Object.hasOwn(value, key)).map((key) => [key, value[key]]))
  : value;

// wheelgap 0.15.0 (as 0.14.0): pypi._files/_supports_python/_fill_json_data and suggest._has_wheel read these file fields, and
// two more for a requirement with --hash options (pypi._sha256: digests.sha256) and under a uv exclude-newer
// (cutoff.before_cutoff: upload_time_iso_8601). Preserve malformed lists/entries and absent fields: normalising them to
// [] could turn "unknown" into a gap. Only a digests object's sha256 is kept; anything else there stays as it is.
const trimFile = (file) => {
  const kept = pickFields(file, ["filename", "requires_python", "yanked", "upload_time_iso_8601", "digests"]);
  if (isObject(kept) && Object.hasOwn(kept, "digests")) kept.digests = pickFields(kept.digests, ["sha256"]);
  return kept;
};
const trimFiles = (files) => Array.isArray(files) ? files.map(trimFile) : files;

// Both range resolution (pypi._newest_matching) and fixes (suggest.suggest) read version -> file list.
export function trimReleases(releases) {
  return isObject(releases)
    ? Object.fromEntries(Object.entries(releases).map(([version, files]) => [version, trimFiles(files)]))
    : releases;
}

// Drop unused PyPI metadata before retaining it or serialising it into Pyodide. Re-audit the fields when the
// worker's wheelgap pin changes: _fill_json_data reads the URLs and info, _newest_matching also reads releases.
export function trimProject(doc) {
  if (!isObject(doc)) return doc;
  const trimmed = pickFields(doc, ["info", "urls", "releases"]);
  if (Object.hasOwn(trimmed, "info")) trimmed.info = pickFields(trimmed.info, ["version", "project_urls", "home_page"]);
  if (Object.hasOwn(trimmed, "urls")) trimmed.urls = trimFiles(trimmed.urls);
  if (Object.hasOwn(trimmed, "releases")) trimmed.releases = trimReleases(trimmed.releases);
  return trimmed;
}

// The file to start from: the first one in `dir` (the folder the URL named), else plan()'s first. plan() lists them
// shallowest folder first and, in a folder, in the order `wheelgap` looks for them there, with a pyproject.toml
// last. Every listed file can be checked, so a lockfile deeper in the repo never outranks a requirements.txt in the
// root, or in the folder the URL named. autoPick() goes no further than that folder and the root: with nothing in
// either, it follows `wheelgap DIR`'s rules for the subfolders instead of taking plan()'s first file.
export function pickLockfile(lockfiles, dir) {
  const inDir = (l) => dir !== null && l.path === `${dir}/${l.path.split("/").pop()}`;
  return lockfiles.find(inDir) ?? lockfiles[0] ?? null;
}

// Words in a requirements file's name (requirements-dev.txt, requirements/test.txt) or its folders that say its
// packages are for the tests, the docs, an example or development, not the project itself: wheelgap 0.14.0's
// sources._SIDE_WORDS, split the way its _is_side() splits a name (tests/test_check_driver.py checks the words).
const SIDE_WORDS = new Set([
  "test", "tests", "testing", "example", "examples", "sample", "samples", "demo", "demos", "doc", "docs",
  "bench", "benchmark", "benchmarks", "fixtures", "templates",
  "dev", "develop", "development", "lint", "ci", "typing",
]);
export function isSideFile(path) {
  const parts = String(path).split("/");
  const base = parts.pop();
  const stem = base.includes(".") ? base.slice(0, base.lastIndexOf(".")) : base;
  return [...parts, stem].some((part) => part.toLowerCase().split(/[^a-z0-9]+/).some((word) => SIDE_WORDS.has(word)));
}

// How far below the root `wheelgap DIR` looks for an input when the root has none (wheelgap 0.14.0's
// sources.NESTED_DEPTH): backend/uv.lock is 1 folder down.
export const NESTED_DEPTH = 3;

const folderOf = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");

// Why the root is a project of its own, in `wheelgap DIR`'s words, so that the one input in its subfolders isn't taken
// for the project's (wheelgap 0.14.0's load_directory() and _unread_project()): a root pyproject.toml whose [project]
// lists nothing, a root setup.py or setup.cfg (`ctx.rootProjectFiles`, from plan()), or a root pyproject.toml that
// describes a project the page couldn't check. `ctx.pyprojects` says what became of each pyproject.toml the page
// tried and moved on from (onResult): "empty", "unread" (wheelgap refused it, and it's a project or may be one),
// "private" or "settings" (tool settings only: no project). null when the root isn't known to be a project.
function rootProject(ctx) {
  const root = ctx.pyprojects?.["pyproject.toml"];
  if (root === "empty") return "Its pyproject.toml lists no dependencies";
  for (const name of ["setup.py", "setup.cfg"]) {
    if ((ctx.rootProjectFiles || []).includes(name)) return `Its own dependencies are in ${name}, which wheelgap can't read`;
  }
  if (root === "unread") return "Its own dependencies are in pyproject.toml, which wheelgap can't read";
  if (root === "private") return "Its own dependencies are in pyproject.toml, which this page can't look up";
  return null;
}

// The file the page checks by itself, with the rules of `wheelgap DIR` (load_directory() and _nested_inputs() in
// wheelgap 0.14.0's src/wheelgap/sources.py, mirrored here since this runs before Python has loaded):
// 1. An exactly-named file in the folder a link names, else in the root: pickLockfile()'s pick, as before.
// 2. Requirements files under other names in the root, as wheelgap's _other_requirements() reads them:
//    requirements*.txt there and any .txt in its requirements/ folder (plan() also marks prod-requirements.txt and
//    the like `other`, which `wheelgap DIR` doesn't read). The only one, unless its name says it's for development, tests, docs or examples (isSideFile), which
//    `wheelgap DIR` never checks on its own. With several, none: which one holds the project's dependencies can't be
//    told from a name.
// 3. Otherwise one input per subfolder up to NESTED_DEPTH folders down (the folders plan() skips are left out), as
//    `wheelgap FOLDER` reads it: its first exactly-named file in plan()'s order, a pyproject.toml last. A
//    pyproject.toml counts unless the driver read it and found no input (`ctx.pyprojectInputs[path]` is false).
//    A failed or capped fetch stays a possible input, so the page can ask where `wheelgap DIR` wouldn't. The only one is
//    checked (`why: "subfolder"`) when its folders' names aren't side words, the whole file list is known
//    (`ctx.partial` false, and no input that isn't side-named in a folder plan() skips but `wheelgap DIR` searches,
//    `ctx.unlistedInputs`: build/requirements.txt), the root isn't a project of its own (rootProject), and no other requirements file could as
//    well be the project's (a lone side one in the root, or one under another name beside it).
// Every other case picks none and returns the files to ask between in `choose`, with `why` saying in which way, so
// the page says so in `wheelgap DIR`'s words (chooseFile): "subfolders", "project" (with `project`, the reason),
// "rivals", "side" and "elsewhere" (no input `wheelgap DIR` reads up to NESTED_DEPTH folders down: only deeper files,
// or requirements files under other names in a subfolder, such as utils/checkers-requirements.txt). Without `why`,
// they're #229's requirements files under other names in the root, or its one side file.
// {lock: null, choose: null} when there's nothing at all.
export function autoPick(lockfiles, dir, ctx = {}) {
  const named = lockfiles.filter((l) => !l.other);
  for (const base of dir ? [dir, ""] : [""]) {
    const here = named.find((l) => folderOf(l.path) === base);
    if (here) return { lock: here, choose: null };
  }
  const hasInput = (path) => !path.endsWith("/pyproject.toml") || ctx.pyprojectInputs?.[path] !== false;
  const others = lockfiles.filter((l) => l.other);
  // wheelgap's _other_requirements(folder): requirements*.txt in the folder, and any *.txt in its requirements/
  // folder. plan() also marks *-requirements.txt and *_requirements.txt, which `wheelgap DIR` doesn't read.
  const otherIn = (folder) => (l) => {
    const at = folderOf(l.path);
    return at === (folder ? `${folder}/requirements` : "requirements") || (at === folder && l.path.split("/").pop().startsWith("requirements"));
  };
  const rootOthers = others.filter(otherIn(""));
  if (rootOthers.length > 1) return { lock: null, choose: rootOthers };
  if (rootOthers.length === 1 && !isSideFile(rootOthers[0].path)) return { lock: rootOthers[0], choose: null };

  const main = [];
  const side = [];
  const folders = new Set();
  for (const l of named) {
    const folder = folderOf(l.path);
    if (!hasInput(l.path) || folders.has(folder) || folder.split("/").length > NESTED_DEPTH) continue;
    folders.add(folder);
    (isSideFile(l.path) ? side : main).push(l);
  }
  const unlisted = (ctx.unlistedInputs || []).filter((p) => !isSideFile(p));
  const partial = ctx.partial || unlisted.length > 0;
  if (main.length === 1 && !partial) {
    const [only] = main;
    const project = rootProject(ctx);
    if (project) return { lock: null, choose: main, why: "project", project };
    const folder = folderOf(only.path);
    const beside = fileKind(only.path) === "requirements"
      ? others.filter((l) => otherIn(folder)(l) && !isSideFile(l.path.split("/").pop()))
      : [];
    const rivals = [...rootOthers, ...beside];
    if (rivals.length) return { lock: null, choose: [only, ...rivals], why: "rivals" };
    return { lock: only, choose: null, why: "subfolder" };
  }
  if (main.length) return { lock: null, choose: main, why: "subfolders" };
  // plan() skips these folders, but the worker can fetch a file there once the visitor chooses it.
  if (unlisted.length) return {
    lock: null, choose: unlisted.map((path) => ({ path, offline: OFFLINE_KINDS.includes(fileKind(path)), added: true })),
    why: "subfolders",
  };
  if (side.length) return { lock: null, choose: [...rootOthers, ...side], why: "side" };
  if (rootOthers.length) return { lock: null, choose: rootOthers }; // #229's lone side file in the root
  if (!lockfiles.length) return { lock: null, choose: null };
  // #229's lone side file anywhere else (examples/requirements-prod.txt), said as before.
  if (lockfiles.length === 1 && lockfiles[0].other && isSideFile(lockfiles[0].path)) return { lock: null, choose: lockfiles };
  return { lock: null, choose: lockfiles, why: "elsewhere" };
}

// wheelgap 0.14.0's sources.file_kind, which picks a file's reader by its name: the reader, or null for a name it
// doesn't read (and a PEP 723 script, a conda environment file or a pip report's .json, which this page doesn't
// offer). Re-check it when worker.mjs's pin changes. A script's lock (tool.py.lock, from `uv lock --script`) is a
// uv.lock since 0.14.0, ahead of requirements*.lock, so requirements.py.lock is one too.
const KINDS = { "uv.lock": "uv", "pylock.toml": "pylock", "poetry.lock": "poetry", "pdm.lock": "pdm", "Pipfile.lock": "pipfile", "pixi.lock": "pixi" };
export function fileKind(path) {
  const base = String(path ?? "").split("/").pop();
  if (base === "pyproject.toml") return "pyproject";
  if (Object.hasOwn(KINDS, base)) return KINDS[base];
  if (base.startsWith("pylock.") && base.endsWith(".toml")) return "pylock";
  if (base.endsWith(".py.lock")) return "uv";
  if (base.startsWith("requirements") && base.endsWith(".lock")) return "requirements";
  if (base.endsWith(".lock") && base.includes("uv")) return "uv";
  if (base.endsWith(".txt") || base.endsWith(".in")) return "requirements";
  return null;
}

// The readers whose lockfiles list each package's files, so the page checks them offline (driver.py's OFFLINE_KINDS,
// which decides by the same rule: a pylock.dev.toml is read like a pylock.toml, never as a lookups file).
const OFFLINE_KINDS = ["uv", "pylock", "poetry", "pdm"];

// Whether a file path not listed by plan() is one wheelgap reads by its name: a lockfile (also in a folder plan()
// skips, or past its limit), a requirements file (*.txt, *.in) or pyproject.toml.
export function isReadableFile(path) {
  return fileKind(path) !== null;
}

// autoPick()'s `why` and `project`, only when it has them, so #229's answers keep their shape.
const pickReason = (pick) => Object.fromEntries(["why", "project"].filter((k) => pick[k]).map((k) => [k, pick[k]]));

// Pick the file to check when a link or query may have named one explicitly.
// Returns { lock, lockfiles, auto, notice, choose }. `lockfiles` has the named file added at the end, marked `added` (so the
// repo's own automatic pick stays first, and the badge never treats it as the default) when it exists in the repo tree and is readable. `notice` says why a named file
// wasn't checked; the page adds which file it checked instead, since that can still change (withoutUnreadable).
// With no file named, or one that can't be checked, the page's own pick is autoPick()'s, so `choose` lists the files
// to ask between when it picks none (lock null); a named file that is checked has choose null.
export function pickRequestedFile(lockfiles, requested, inTree, dir, ctx = {}) {
  if (!requested) {
    const pick = autoPick(lockfiles, dir, ctx);
    return { lock: pick.lock, lockfiles, auto: true, notice: null, choose: pick.choose, ...pickReason(pick) };
  }
  const existing = lockfiles.find((l) => l.path === requested);
  if (existing) {
    return { lock: existing, lockfiles, auto: false, notice: null, choose: null };
  }
  if (inTree && isReadableFile(requested)) {
    const added = { path: requested, offline: OFFLINE_KINDS.includes(fileKind(requested)), added: true };
    return { lock: added, lockfiles: [...lockfiles, added], auto: false, notice: null, choose: null };
  }
  const notice = !isReadableFile(requested)
    ? `${requested} isn't a file this page reads.`
    : `${requested} wasn't found in this repository.`;
  const pick = autoPick(lockfiles, dir, ctx);
  return { lock: pick.lock, lockfiles, auto: true, notice, choose: pick.choose, ...pickReason(pick) };
}

// After wheelgap couldn't read `failed`: the repo's other files to pick from instead, or null to report the error.
// Only for a pyproject.toml the page picked itself: it's listed without knowing whether it has [project]
// dependencies to read (many hold only tool settings), so the repo's next file is the better answer. A file the
// visitor chose, or a lockfile that's broken, is reported instead.
export function withoutUnreadable(lockfiles, failed, auto) {
  const rest = lockfiles.filter((l) => l.path !== failed);
  return auto && failed.split("/").pop() === "pyproject.toml" && rest.length ? rest : null;
}

// An all-private pyproject has no browser answer. Use the driver's entry count, not private.length: its display
// names are deduplicated, while listed counts repeated requirements (for example, with different markers).
// When that's because installer settings beside it or above it couldn't all be read (configs_unread, configs_unknown:
// see privateText), the reason says so instead.
export function privatePyprojectReason(result) {
  if (!(!result.error && result.looked_up && result.lockfile?.split("/").pop() === "pyproject.toml"
    && result.packages === 0 && result.listed > 0 && result.private_count === result.listed)) return null;
  if (result.configs_unknown) return "GitHub listed only part of the repo's files, so installer settings that apply to it may be missing";
  if (result.configs_unread?.length) return `installer settings that apply to it couldn't be read here (${result.configs_unread.join(", ")})`;
  return "its index or source settings don't identify which packages are from PyPI";
}

// Why a file's result is no answer, so that withoutUnreadable() may move on from it, or null when the result stands:
// wheelgap couldn't read it, it lists no dependencies, or every pyproject dependency was skipped as private.
// Other skipped packages, or ones not installed on the targets picked, still constitute an answer.
export function unreadableReason(result) {
  if (result.kind === "source") return result.error || "wheelgap couldn't read it";
  if (!result.error && result.looked_up && result.listed === 0) return "it lists no dependencies";
  return privatePyprojectReason(result);
}

// A platform's tile, from its counts ({wheel, source, missing, unknown}): how many packages have no wheel there, a ✓
// only when every package was checked and has one, and a ? when none is known to lack one but some couldn't be
// checked, where a ✓ would read as a pass. `outside`: the lock leaves this target out, so nothing is counted.
export function tileText(c, outside, notChecked = 0) {
  if (outside) return { mark: "–", note: "not locked" };
  const without = c.source + c.missing; // unknown is in the tooltip, never counted as "without a wheel"
  if (without) return { mark: String(without), note: "without a wheel" };
  if (notChecked) return { mark: "?", note: `${notChecked + c.unknown} not checked` };
  return c.unknown ? { mark: "?", note: `${c.unknown} unknown` } : { mark: "✓", note: "all wheels" };
}

export function targetOutsideLock(result, target) {
  return result.outside_lock.includes(target.python) || (result.outside_environments || []).includes(target.label);
}

// uv's environments can restrict Python as well as the platform. With several Pythons picked, name both so a
// target left out for one Python doesn't read as though every selected Python on that platform is excluded.
export function environmentsText(result) {
  const excluded = result.targets.filter((t) => (result.outside_environments || []).includes(t.label));
  if (!excluded.length) return null;
  const names = Object.fromEntries(PLATFORMS);
  const severalPythons = new Set(result.targets.map((t) => t.python)).size > 1;
  const targets = excluded.map((t) => `${names[t.platform] || t.platform}${severalPythons ? ` on Python ${t.python}` : ""}`);
  const pronoun = targets.length === 1 ? "it" : "them";
  return `${result.lockfile} is locked for [tool.uv] environments that leave out ${targets.join(", ")}, so uv sync fails there. Add ${pronoun} to environments and run uv lock to check ${pronoun}.`;
}

// Why packages of a looked-up file are unknown, from the worker's count of the lookups that got no answer
// ({cap, over_cap, not_found, failed}), or null when every lookup was answered (or the file needed none).
export function missedText(missed, lockfile) {
  if (!missed) return null;
  const why = [
    missed.over_cap ? `${missed.over_cap} beyond the ${missed.cap} packages this page looks up for one file` : null,
    missed.failed ? `${missed.failed} whose lookup failed or timed out (check again to retry)` : null,
    missed.not_found ? `${missed.not_found} that PyPI doesn't have under that name or version` : null,
  ].filter(Boolean);
  if (!why.length) return null;
  const local = missed.over_cap || missed.failed ? ` uvx wheelgap ${lockfile} in a checkout looks them up.` : "";
  return `Not looked up on PyPI, so shown as unknown: ${why.join("; ")}.${local}`;
}

// Why a looked-up file's packages were kept off pypi.org (driver.check's `private`), or null when none were. The
// driver keeps them off when the file, or a uv.toml, pyproject.toml or pdm.toml beside it or above it (`configs`),
// names another index; and when one of those settings files the repo has couldn't be fetched or is named in another
// case (`configs_unread`), or GitHub cut the file list short, so one may be missing from it (`configs_unknown`).
export function privateText(r) {
  const names = r.private || [];
  if (!names.length) return null;
  const list = (items, most = 8) => `${items.slice(0, most).join(", ")}${items.length > most ? `, and ${items.length - most} more` : ""}`;
  const after = `so these may not be PyPI's packages and their names aren't sent to pypi.org: ${list(names)}.`;
  const unread = r.configs_unread || [];
  if (r.configs_unknown || unread.length) {
    const why = r.configs_unknown
      ? `GitHub listed only part of this repo's files, so a uv.toml, pyproject.toml or pdm.toml beside ${r.lockfile} or in a folder above it may be missing from the list`
      : `${list(unread, 3)} (beside ${r.lockfile} or in a folder above it) couldn't be read here`;
    // wheelgap's CLI looks a requirements file's packages up on PyPI unless --index-url names another index, so the
    // command a visitor runs says so: the plain one would send these names to pypi.org.
    const retry = r.configs_unknown
      ? `In a checkout, run uvx wheelgap --index-url with your project's index and ${r.lockfile}: it reads them all, and without --index-url it would look these names up on PyPI.`
      : `Check again to retry, or in a checkout run uvx wheelgap --index-url with your project's index and ${r.lockfile}: without --index-url it would look these names up on PyPI.`;
    return `Not checked: ${why}. Such a file can point installers at an index other than PyPI (a [tool.uv] index, say), ${after} ${retry}`;
  }
  const near = (r.configs || []).filter((c) => c !== r.lockfile);
  const where = near.length ? `${r.lockfile} or its installer settings (${list(near, 3)})` : r.lockfile;
  return `Not checked: ${where} names an index or source other than PyPI (an --index-url or --extra-index-url line, a [tool.uv] index or sources setting, a Pipfile source), ${after} To check them on that index, run uvx wheelgap --index-url with its URL in a checkout.`;
}

export const ARM_PLATFORMS = ["linux-aarch64", "musl-aarch64", "macos-arm64"];

// Page state <-> URL query, so a result can be shared. Unknown platforms and Pythons are dropped.
export function toQuery(state) {
  const q = new URLSearchParams();
  q.set("repo", `${state.repo.owner}/${state.repo.name}`);
  if (state.repo.ref) q.set("ref", state.repo.ref);
  if (state.lockfile) q.set("lock", state.lockfile);
  if (state.armPreset) q.set("preset", "arm");
  if (state.pythons?.length) q.set("py", state.pythons.join(","));
  if (state.platforms?.length) q.set("t", state.platforms.join(","));
  return q.toString().replace(/%2F/g, "/").replace(/%2C/g, ",");
}

// The Markdown for a README badge that links to the check of a repo. Only the repo goes in the link, never the ref,
// Pythons or platforms, so a click always checks the default branch as it is that day, on the targets its CI names
// then. `lock` is added only when the file shown (`lockfile`) isn't the one the page would pick by itself
// (`defaultLock`, from pickLockfile()), as in a monorepo. URLSearchParams encodes whatever could end the Markdown
// link early: a space, a quote or a bracket in a path.
export const BADGE_URL = "https://wheelgap.github.io/tracker/check/badge.svg";
export const CHECK_URL = "https://wheelgap.github.io/tracker/check/";
export function badgeMarkdown(repo, lockfile, defaultLock) {
  const q = new URLSearchParams();
  q.set("repo", `${repo.owner}/${repo.name}`);
  if (lockfile && lockfile !== defaultLock) q.set("lock", lockfile);
  return `[![Check wheels](${BADGE_URL})](${CHECK_URL}?${q.toString().replace(/%2F/g, "/")})`;
}

// The Pythons (py=) and platforms (t=) a query names, less any this page doesn't know.
function queryTargets(q) {
  const known = new Set(PLATFORMS.map(([p]) => p));
  const list = (k, ok) => (q.get(k) || "").split(",").filter((v) => ok(v));
  return {
    pythons: list("py", (v) => PYTHONS.includes(v) || /^3\.(1[0-9])t?$/.test(v)),
    platforms: list("t", (v) => known.has(v)),
  };
}

export function namedPresetFromQuery(search) {
  const q = new URLSearchParams(search);
  return q.get("preset")?.toLowerCase() === "arm" ? "arm" : null;
}

export function fromQuery(search) {
  const q = new URLSearchParams(search);
  const repoText = q.get("repo");
  if (!repoText) return null;
  const repo = parseRepo(repoText);
  if (!repo) return null;
  const ref = q.get("ref");
  if (ref && validRef(ref)) repo.ref = ref;
  const lock = q.get("lock");
  const named = namedPresetFromQuery(search);
  return {
    repo,
    lockfile: lock && lock.split("/").every((p) => p && p !== "." && p !== "..") && lock.length < 300 ? lock : null,
    ...(named ? { preset: named } : {}),
    ...queryTargets(q),
  };
}

// A link with targets and no repo, as from a platform page's box (?t=win-arm64, ?py=3.14t), or ?preset=arm:
// the Pythons and platforms to check when checking a repo. null if it names none this page knows.
export function presetFromQuery(search) {
  const q = new URLSearchParams(search);
  if (q.get("repo")) return null;
  const named = namedPresetFromQuery(search);
  if (named === "arm") {
    return { name: "arm", pythons: queryTargets(q).pythons, platforms: [...ARM_PLATFORMS] };
  }
  const preset = queryTargets(q);
  return preset.pythons.length || preset.platforms.length ? preset : null;
}

// The repo's own targets with a preset's added (each once, the repo's first).
export function withPreset(own, extra) {
  return [...new Set([...own, ...(extra || [])])];
}

// The Python versions in display order: 3.13, 3.14, 3.14t, 3.15, 3.15t.
export function sortPythons(pythons) {
  const key = (v) => {
    const [maj, min] = v.replace(/t$/, "").split(".").map(Number);
    return maj * 1000 + min * 2 + (v.endsWith("t") ? 1 : 0);
  };
  return [...new Set(pythons)].sort((a, b) => key(a) - key(b));
}

// The free-threaded build of the newest Python picked, for the "+ free-threaded" shortcut (null if it's already in).
export function freeThreaded(pythons) {
  const plain = sortPythons(pythons).filter((v) => !v.endsWith("t"));
  const newest = plain.length ? plain[plain.length - 1] : "3.15";
  const [, min] = newest.split(".").map(Number);
  const ft = `3.${Math.max(min, 13)}t`;
  return pythons.includes(ft) ? null : ft;
}

// One row's fix, for the table and the prompt: {kind, version?, text}. kind is one of:
// "all" (one release has a wheel for every gap), "some" (releases for some gaps), "loses" (every newer release with a
// wheel for a gap drops a wheel the pin has elsewhere), "none" (no newer release has one), "private" (not looked up:
// its index isn't known to be PyPI, as with the CLI's --suggest, so its name stays off pypi.org), "unchecked" (no gap to fix: couldn't be checked) or
// "pending" (not looked up yet, or the lookup failed).
export function fixFor(row, fixes) {
  if (!row.gaps.length) return { kind: "unchecked", text: "" };
  if (row.lookup === false) return { kind: "private", text: "not looked up (index not known to be PyPI)" };
  const fix = fixes?.[`${row.name}==${row.version}`];
  if (fix === undefined) return { kind: "pending", text: "" };
  const found = Object.entries(fix.found);
  const loses = fix.loses || [];
  if (!found.length) {
    return loses.length
      ? { kind: "loses", text: "only releases that drop a wheel elsewhere" }
      : { kind: "none", text: "no newer release has a wheel" };
  }
  const versions = [...new Set(found.map(([, v]) => v))];
  const major = (v) => String(v).split(".")[0];
  const caution = versions.some((v) => major(v) !== major(row.version)) ? " (a new major version)" : "";
  if (found.length === row.gaps.length && versions.length === 1) {
    return { kind: "all", version: versions[0], text: `${versions[0]}${caution}` };
  }
  return {
    kind: "some",
    version: versions[versions.length - 1],
    text: `${versions.join(" or ")}${caution} for ${found.length} of ${row.gaps.length} gaps`,
  };
}

// The rows with a gap (or a target that couldn't be checked) on one Python, most such platforms first.
export function rowsFor(result, python) {
  const labels = result.targets.filter((t) => t.python === python).map((t) => t.label);
  const marked = (r, l) => r.gaps.includes(l) || (r.unknown || []).includes(l);
  return result.rows
    .map((r) => ({ ...r, here: labels.filter((l) => GAP.has(r.statuses[l]) && marked(r, l)) }))
    .filter((r) => r.here.length)
    .sort((a, b) => b.here.length - a.here.length || a.name.localeCompare(b.name));
}

// The headline numbers: distinct packages with no wheel somewhere (gaps), distinct packages that couldn't be checked
// somewhere and have no gap (unknown), out of how many, on how many counted targets (of how many picked).
export function headline(result) {
  const gaps = new Set(result.rows.filter((r) => r.gaps.length).map((r) => r.name));
  const unknown = new Set(result.rows.filter((r) => (r.unknown || []).length && !gaps.has(r.name)).map((r) => r.name));
  const included = result.targets.filter((t) => !targetOutsideLock(result, t));
  const unknownTargets = included.filter((t) => result.unknown_environments?.[t.label]).length;
  return { gaps: gaps.size, unknown: unknown.size, packages: result.packages, targets: included.length - unknownTargets, unknownTargets,
    picked: result.targets.length };
}

function cliTargets(result, pythons, platforms) {
  if (!pythons.length || !platforms.length) return null;
  const refused = (result.targets || []).filter((t) =>
    (result.outside_environments || []).includes(t.label) || result.unknown_environments?.[t.label]);
  if (!refused.length) return { pythons, platforms, covered: null };
  const covered = result.targets.filter((t) => !refused.includes(t) && pythons.includes(t.python) && platforms.includes(t.platform));
  if (!covered.length) return null;
  const has = (python, platform) => covered.some((t) => t.python === python && t.platform === platform);
  // -p and -t form a Cartesian product: keep the larger rectangle with no refused or unchecked pair.
  const safePlatforms = platforms.filter((platform) => pythons.every((python) => has(python, platform)));
  const safePythons = pythons.filter((python) => platforms.every((platform) => has(python, platform)));
  if (safePlatforms.length && safePlatforms.length * pythons.length >= safePythons.length * platforms.length) {
    platforms = safePlatforms;
  } else if (safePythons.length) {
    pythons = safePythons;
  } else {
    // Crossed exclusions can empty both rectangles even when an individual pair is covered.
    pythons = [covered[0].python];
    platforms = [covered[0].platform];
  }
  return { pythons, platforms, covered };
}

// The `uvx wheelgap` command for covered targets, or null when none of the selection can be checked.
export function cliCommand(result, pythons, platforms) {
  const selected = cliTargets(result, pythons, platforms);
  if (!selected) return null;
  const lock = /^[A-Za-z0-9._\/-]+$/.test(result.lockfile) ? result.lockfile : `'${result.lockfile.replace(/'/g, "")}'`;
  return `uvx wheelgap ${lock} -p ${sortPythons(selected.pythons).join(",")} -t ${selected.platforms.join(",")}`;
}

// From wheelgap 0.16.0, the compare-to gate without -p checks each side on its own .python-version (wheelgap#870), so
// a pull request that only bumps it is caught. The workflow leaves -p out only when that's sure to check what the page
// selected: the lockfile is at the root (wheelgap reads .python-version beside it), its pyproject.toml sets no
// [tool.wheelgap] python (read first), and wheelgap's own reading of the file (`python_version`) is exactly the one
// Python selected. Anything else keeps -p, which the gate then needs.
export function gateReadsPythonVersion(result, pythons, detected, version) {
  const m = /^(\d+)\.(\d+)\.(\d+)/.exec(version || "");
  const atLeast016 = !!m && (Number(m[1]) > 0 || Number(m[2]) >= 16);
  const read = detected?.python_version;
  return atLeast016 && !result.lockfile.includes("/") && result.config_python === false
    && Array.isArray(read) && read.length === 1 && pythons.length === 1 && pythons[0] === read[0];
}

// The Action splits arguments without interpreting shell quotes, so only offer literal paths.
export function workflowYaml(result, pythons, platforms, version, detected = null) {
  if (!version || !/^[A-Za-z0-9._\/-]+$/.test(result.lockfile)) return null;
  const command = cliCommand(result, pythons, platforms);
  if (!command) return null;
  const selected = cliTargets(result, pythons, platforms);
  const fromFile = gateReadsPythonVersion(result, selected.pythons, detected, version);
  const args = fromFile ? `${result.lockfile} -t ${selected.platforms.join(",")}` : command.slice("uvx wheelgap ".length);
  const quoted = JSON.stringify(args) + (fromFile ? "  # the Python comes from .python-version" : "");
  return `name: wheelgap
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  wheels:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: wheelgap/wheelgap@v${version}
        with:
          args: ${quoted}
          compare-to: base
          comment: true
`;
}

const PACKAGE_NAME = /^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$/;

// Read the published PyPI package name from a root setup.cfg ([metadata] name) or pyproject.toml ([project] name).
// Only accepts a plain valid package name (never attr:, file:, or characters a package name can't have). Anything
// read differently from configparser or TOML (a value continued on the next line, a quoted or dotted key) is null.
export function projectNameFromMetadata(filename, text) {
  if (typeof text !== "string") return null;
  let section = null;
  if (filename === "setup.cfg") {
    let key = false; // a key seen in this section: an indented line after it continues its value (configparser)
    const lines = text.split(/\r?\n/);
    const indent = (raw) => raw.match(/^\s*/)[0].length;
    for (let i = 0; i < lines.length; i++) {
      const raw = lines[i];
      const line = raw.trim();
      if (!line || line.startsWith("#") || line.startsWith(";")) continue;
      if (key && /^\s/.test(raw)) continue;
      // configparser's section names are case-sensitive and run to the line's last "]"; setuptools reads [metadata].
      const hdr = line.match(/^\[(.+)\]/);
      if (hdr) {
        section = hdr[1];
        key = false;
        continue;
      }
      key = true;
      if (section === "metadata") {
        const m = line.match(/^name\s*[=:]\s*(.*)$/i);
        if (m) {
          const val = m[1].trim();
          if (/^(?:attr|file)\s*:/i.test(val)) return null;
          // The next line that isn't blank or a comment, indented deeper than the key, continues the value
          // ("httpie\nevil" to configparser, blank lines in between or not): not a plain name.
          const next = lines.slice(i + 1).find((l) => l.trim() && !/^\s*[#;]/.test(l));
          if (next !== undefined && indent(next) > indent(raw)) return null;
          return PACKAGE_NAME.test(val) ? val : null;
        }
      }
    }
    return null;
  }
  if (filename === "pyproject.toml") {
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      // A multi-line string isn't tracked, so a "name = ..." inside one could be read as a key: fail closed.
      if (line.includes('"""') || line.includes("'''")) return null;
      // [table] or [[array.of.tables]], with spaces inside the brackets and a comment after, as TOML allows.
      const hdr = line.match(/^\[(\[?)\s*([^\[\]]*?)\s*\](\]?)\s*(?:#.*)?$/);
      if (hdr) {
        section = hdr[1] || hdr[3] ? `[${hdr[2]}]` : hdr[2];
        continue;
      }
      if (line.startsWith("[")) {
        section = null; // a header this doesn't read (a quoted name): nothing under it is [project]'s
        continue;
      }
      if (section === "project") {
        const m = line.match(/^name\s*=\s*(?:"([^"\\]+)"|'([^']+)')\s*(?:#.*)?$/);
        if (m) {
          const val = (m[1] ?? m[2]).trim();
          return PACKAGE_NAME.test(val) ? val : null;
        }
      }
    }
  }
  return null;
}

// The root files load() reads a project name from, in order, when the page has nothing else to check: a lone root
// pyproject.toml (it may fail to read: no [project] table, or dynamic dependencies), then a root setup.cfg. A
// pyproject.toml with only [build-system] beside a setup.cfg is the usual setuptools layout, so both are tried.
export function metadataFiles(lockfiles, paths) {
  const lonePyproject = lockfiles.length === 1 && lockfiles[0].path === "pyproject.toml";
  if (lockfiles.length && !lonePyproject) return [];
  return [...(lonePyproject ? ["pyproject.toml"] : []), ...(paths.includes("setup.cfg") ? ["setup.cfg"] : [])];
}

// The `uvx wheelgap --deps <package>` command for a library published on PyPI.
export function packageCliCommand(packageName, pythons, platforms) {
  if (!PACKAGE_NAME.test(String(packageName ?? ""))) return null;
  const parts = [`uvx wheelgap --deps ${packageName}`];
  if (pythons?.length) parts.push(`-p ${sortPythons(pythons).join(",")}`);
  if (platforms?.length) parts.push(`-t ${platforms.join(",")}`);
  return parts.join(" ");
}

// Look up a fill the Python driver already matched, for display only.
const gapWheelCell = (row, gapWheels, target) =>
  gapWheels?.cells.find((cell) => cell.name === row.name && cell.version === row.version && cell.target === target);
export function gapWheelFor(row, gapWheels, target) {
  return Boolean(gapWheelCell(row, gapWheels, target));
}

// The "gap wheel" tag's tooltip. As wheelgap --fix says it, a gap wheel for a gap an upgrade fixes too (the driver's
// `fallback`) is only for when the package can't be upgraded.
export function gapWheelTitle(row, gapWheels, target) {
  const cell = gapWheelCell(row, gapWheels, target);
  if (!cell) return "";
  return cell.fallback ? `if you can't upgrade ${row.name}: ${gapWheels.unofficial}` : gapWheels.unofficial;
}

// The note above the gap wheel instructions, on the page itself: a touch screen or a keyboard never shows a tooltip.
// With an upgrade among the fixes, it says what --fix's "As a fallback" says: upgrade first.
export function gapWheelsNote(gapWheels) {
  if (!gapWheels?.text) return "";
  const what = `Gap wheels are ${gapWheels.unofficial}.`;
  return gapWheels.upgrades
    ? `Upgrade first: where the Fix column names an official release, a gap wheel is only for when you can't upgrade. ${what}`
    : what;
}

// The Fix column's text when no release fixes a row: how many of the row's gaps a gap wheel fills, so a wheel for
// one target is never read as a fix for all of them. null when none is filled.
export function gapWheelFixText(row, gapWheels) {
  const filled = row.gaps.filter((target) => gapWheelFor(row, gapWheels, target)).length;
  if (!filled) return null;
  return filled === row.gaps.length ? "gap wheel available" : `gap wheel for ${filled} of ${row.gaps.length} gaps`;
}

// The check scripts/build_pages.py's valid_issues_url() makes before the package page links an issues_url (it's
// data from the package's PyPI metadata): an https:// URL with a host, printable ASCII only, no spaces or control
// characters, and no user@ part. Read from the text itself, as urlsplit reads it, so "https:///issues" has no host
// (WHATWG's URL would read one) and "https://a@b.example" is refused even with an empty user.
export function validIssuesUrl(url) {
  if (typeof url !== "string" || !/^[\x21-\x7E]+$/.test(url)) return false;
  const authority = url.match(/^https:\/\/([^/?#]*)/i)?.[1];
  if (!authority || authority.includes("@")) return false;
  try {
    const u = new URL(url);
    return u.protocol === "https:" && Boolean(u.hostname);
  } catch {
    return false;
  }
}

// The links under a row's Fix text when no release fixes it (`none` or `loses`) and no gap wheel fills it: the
// package's tracker page when the tracker has it, and its maintainers' issue tracker when that's known and valid.
// `trackerPkg` is what loadLab() kept for the package ({ok, builds, issues_url}). A row not looked up gets none.
export function fixLinks(row, f, trackerPkg = null, gapWheels = null) {
  if (!row || !f || row.lookup === false) return [];
  if (f.kind !== "none" && f.kind !== "loses") return [];
  if (gapWheels && gapWheelFixText(row, gapWheels)) return [];
  const links = [];
  const name = canonicalName(row.name || "");
  if (trackerPkg?.ok === true && name) links.push({ text: "coverage and build results", href: `../p/${name}/` });
  const issuesUrl = trackerPkg?.issues_url;
  if (validIssuesUrl(issuesUrl)) links.push({ text: "ask the maintainers", href: issuesUrl, rel: "noopener nofollow" });
  return links;
}

// A prompt to paste into Claude Code (or any coding agent): the gaps, the bumps that fix them, and how to confirm.
export function fixPrompt(repoName, result, fixes, pythons, platforms, gapWheels = null, tracker = {}, notChecked = 0) {
  const selected = cliTargets(result, pythons, platforms);
  if (!selected) return "No selected target is known to be covered by the lockfile's environments. Choose a covered target before checking again.";
  const groups = { all: [], some: [], loses: [], none: [], private: [], pending: [] };
  for (const r of result.rows) {
    const f = fixFor(r, fixes);
    if (f.kind === "unchecked") continue;
    const gaps = r.gaps.join(", ");
    if (f.kind === "all") groups.all.push(`- ${r.name} ${r.version} -> ${f.text}`);
    else if (f.kind === "some") groups.some.push(`- ${r.name} ${r.version} -> ${f.text} (gaps on ${gaps})`);
    else if (f.kind === "none" || f.kind === "loses") {
      const issuesUrl = tracker?.[canonicalName(r.name)]?.issues_url;
      const ask = validIssuesUrl(issuesUrl) ? ` (ask the maintainers: ${issuesUrl})` : "";
      groups[f.kind].push(`- ${r.name} ${r.version}: ${gaps}${ask}`);
    } else groups[f.kind].push(`- ${r.name} ${r.version}: ${gaps}`);
  }
  const where = selected.covered ? selected.covered.map((t) => t.label).join(", ")
    : `Python ${sortPythons(pythons).join(", ")} on ${platforms.join(", ")}`;
  const lines = [
    `In ${repoName}, wheelgap found dependencies in ${result.lockfile} with no prebuilt wheel for some of the targets we checked (${where}), so they'd be compiled from source or fail to install.`,
    "",
  ];
  const section = (key, title) => groups[key].length && lines.push(title, ...groups[key], "");
  section("all", "Bump these to the release named, which has wheels for every target where the pinned one is missing one:");
  section("some", "These have a newer release with wheels for some of the gaps:");
  section("loses", "For these, every newer release with the missing wheel drops a wheel the pinned one has elsewhere, so a bump trades one gap for another:");
  section("none", "No newer release has a wheel for these (consider dropping the target, another package, or building wheels):");
  section("private", "These weren't looked up, since the lockfile doesn't record their index as PyPI (Poetry and PDM locks don't, nor Git or path sources); look for a newer release with wheels on the index they come from:");
  section("pending", "These weren't looked up on PyPI, so check them with `uvx wheelgap --explain --suggest`:");
  if (gapWheels?.text) {
    const when = gapWheels.upgrades
      ? "As a fallback, only where a bump above isn't possible or no release covers the gap"
      : "For gaps a release bump does not cover";
    lines.push(`${when}, these gap wheels are ${gapWheels.unofficial}:`, gapWheels.text, "");
  }
  const indexFlag = notChecked > 0 ? " --index-url YOUR_INDEX_URL" : "";
  const indexNote = notChecked > 0 ? " (replace YOUR_INDEX_URL with the project's package index URL)" : "";
  lines.push(
    `Check each bump against our version constraints (a new major version may need code changes), update the lockfile with the project's own tool, and confirm with${indexNote}:`,
    `  ${cliCommand(result, pythons, platforms)}${indexFlag}`,
    ...(selected.covered && selected.covered.length > selected.pythons.length * selected.platforms.length
      ? [`This command checks only Python ${sortPythons(selected.pythons).join(", ")} on ${selected.platforms.join(", ")}; check the other listed targets separately.`] : []),
    "",
    "To let the agent check packages itself next time: claude mcp add wheelgap -- uvx --from wheelgap wheelgap-mcp",
  );
  return lines.join("\n");
}

// What follows a count that leaves out the packages kept off pypi.org as a private index's: the headline, the share
// line and the gaps note say it in the same words.
export function notCheckedTail(n) {
  return n ? `; ${n} more ${n === 1 ? "wasn't" : "weren't"} checked (${n === 1 ? "its" : "their"} index isn't known to be PyPI)` : "";
}

function unknownEnvironmentsTail(h) {
  const n = h.unknownTargets;
  return n ? `; ${n} target${n === 1 ? "" : "s"} couldn't be checked (the lock's environments don't say whether ${n === 1 ? "it is" : "they are"} covered)` : "";
}

// Migration-worded verdict sentence for the "Moving to ARM?" preset.
export function armVerdictText(h, notChecked = 0) {
  if ((h.targets === 0 && h.unknownTargets) || h.packages === 0) return verdictText(h, notChecked);
  const environments = unknownEnvironmentsTail(h);
  const tail = notCheckedTail(notChecked) + environments;
  const ready = Math.max(0, h.packages - h.gaps - (h.unknown || 0));
  if (h.gaps === 0 && h.unknown) {
    return `${ready} of ${h.packages} ${h.packages === 1 ? "package" : "packages"} install on ARM as-is; ${h.unknown} couldn't be checked${tail}`;
  }
  if (h.gaps === 0) {
    const lead = h.packages === 1 ? "1 package installs" : `${ready} of ${h.packages} packages install`;
    return `${notChecked || h.unknownTargets ? "" : "✓ "}${lead} on ARM as-is${tail}`;
  }
  const failCount = h.gaps === 1 ? "this 1" : `these ${h.gaps}`;
  const unknown = h.unknown ? `; ${h.unknown} couldn't be checked` : "";
  return `${ready} of ${h.packages} ${h.packages === 1 ? "package" : "packages"} install on ARM as-is; ${failCount} would build from source or fail${unknown}${tail}`;
}

// The verdict's headline sentence.
export function verdictText(h, notChecked = 0) {
  const environments = unknownEnvironmentsTail(h);
  if (h.targets === 0 && h.unknownTargets) return `No targets were checked${environments}`;
  // Nothing to count (every package skipped, or none listed): never a ✓, which would read as a pass.
  if (h.packages === 0) return `No packages were checked${environments}`;
  const tail = notCheckedTail(notChecked) + environments;
  const checked = notChecked ? "checked " : "";
  // "both" only when nothing else was picked: next to "1 target couldn't be checked", or with a picked target outside
  // the lock or its environments, it would miscount.
  const picked = h.picked ?? h.targets + (h.unknownTargets || 0);
  const two = picked === 2 ? "both targets" : "the 2 checked targets";
  const where = h.targets === 1 ? "this target" : h.targets === 2 ? two : `all ${h.targets} targets`;
  if (h.gaps === 0 && h.unknown) {
    // "1 of 3 couldn't be checked", not "1 of 3 checked packages couldn't be checked", which contradicts itself.
    return `No package is missing a wheel, but ${h.unknown} of ${h.packages} couldn't be checked on ${h.targets === 1 ? "this target" : "some targets"}${tail}`;
  }
  if (h.gaps === 0) {
    const count = h.packages === 1 ? `1 ${checked}package has` : `All ${h.packages} ${checked}packages have`;
    return `${notChecked || h.unknownTargets ? "" : "✓ "}${count} a wheel for ${where}${tail}`;
  }
  const some = h.targets === 1 ? "this target" : `at least one of the ${h.targets} targets`;
  const count = h.packages === 1 ? `1 ${checked}package has` : `${h.gaps} of ${h.packages} ${checked}packages ${h.gaps === 1 ? "has" : "have"}`;
  return `${count} no wheel for ${some}${tail}`;
}

// Heading and whether to show the coding-agent fix prompt for the bottom section.
export function nextSection(h, notChecked = 0) {
  if (h.gaps > 0) return { title: "Fix it", showPrompt: true };
  if (h.unknown > 0 || notChecked > 0 || h.targets === 0 || h.packages === 0) {
    return { title: "Check it locally", showPrompt: false };
  }
  return { title: "Keep it green", showPrompt: false };
}

// One-line plain-text summary of a result, ending with the share link. Built as text, never as HTML. The line is
// pasted where the page's alerts don't follow it, so `notChecked` (the packages left off pypi.org as a private
// index's, which the counts leave out) is said in the line itself, and a result with any is never a ✓.
export function shareText(repoName, h, pythons, platforms, url, notChecked = 0) {
  const environments = unknownEnvironmentsTail(h);
  const tail = `${notCheckedTail(notChecked)}${environments} (checked with wheelgap) ${url}`;
  if (h.targets === 0 && h.unknownTargets) return `${repoName}: no targets were checked${tail}`;
  if (h.packages === 0) {
    return `${repoName}: no dependencies were checked${environments} (checked with wheelgap) ${url}`;
  }
  if (h.targets === 0) {
    return `${repoName}: lockfile leaves out every target picked${tail}`;
  }
  if (h.gaps === 0 && h.unknown) {
    const where = h.targets === 1 ? "1 target" : "some targets";
    return `${repoName}: no dependency is missing a wheel, but ${h.unknown} of ${h.packages} couldn't be checked on ${where}${tail}`;
  }
  const noun = `${notChecked > 0 ? "checked " : ""}${h.packages === 1 ? "dependency" : "dependencies"}`;
  if (h.gaps === 0) {
    const deps = h.packages === 1 ? `1 ${noun} has` : `all ${h.packages} ${noun} have`;
    const pyList = sortPythons(pythons).join(", ");
    const plats = platforms.length === 1 ? "1 platform" : `${platforms.length} platforms`;
    // Environment markers can leave only some Python/platform pairs. Naming each axis would imply their full
    // cross product was checked (for example Linux on 3.13 and Windows on 3.14 doesn't check Windows on 3.13).
    const where = h.targets < pythons.length * platforms.length
      ? `for the ${h.targets} checked targets` : `on Python ${pyList} for ${plats}`;
    return `${notChecked || h.unknownTargets ? "" : "✓ "}${repoName}: ${deps} a wheel ${where}${tail}`;
  }
  const verb = h.gaps === 1 ? "has" : "have";
  const where = h.targets === 1 ? "1 target" : `at least one of ${h.targets} targets`;
  return `${repoName}: ${h.gaps} of ${h.packages} ${noun} ${verb} no wheel on ${where}${tail}`;
}

// "Ready for what's next?" shortcuts: the platforms and Pythons people most often move to, that aren't picked yet.
// Each is {label, pythons, platforms}: the whole selection to switch to.
export function nextSteps(pythons, platforms) {
  const out = [];
  const add = (label, py, plats) => out.push({ label, pythons: sortPythons(py), platforms: PLATFORMS.map(([p]) => p).filter((p) => plats.includes(p)) });
  const ft = freeThreaded(pythons);
  if (ft) add(`Free-threaded ${ft}`, [...pythons, ft], platforms);
  if (!platforms.includes("win-arm64")) add("Windows on ARM", pythons, [...platforms, "win-arm64"]);
  if (!platforms.includes("linux-aarch64")) add("Linux ARM64", pythons, [...platforms, "linux-aarch64"]);
  if (!platforms.includes("musl-x86_64") && !platforms.includes("musl-aarch64")) add("Alpine Linux", pythons, [...platforms, "musl-x86_64", "musl-aarch64"]);
  if (!pythons.includes(NEWEST_PYTHON)) add(`Python ${NEWEST_PYTHON}`, [...pythons, NEWEST_PYTHON], platforms);
  const all = PLATFORMS.map(([p]) => p);
  const everyFt = ft ? [...pythons, ft] : pythons;
  if (out.length > 1) add("Everything", everyFt, all);
  return out;
}

// The build lab's verdict for one result (a copy of labVerdict in ../logic.js; tests/site/check-logic.test.mjs checks
// they agree): {kind, text}, where a wheel with no extension module is never called a working compiled build.
export function labVerdict(r) {
  const mins = (s) => (s < 90 ? `${s} s` : `${Math.round(s / 60)} min`);
  if (r.outcome === "timeout") return { kind: "slow", text: `didn't finish building in ${mins(r.seconds)}` };
  if (r.outcome === "failed" && r.reason === "unsupported platform") return { kind: "unsupported", text: "the package doesn't support this platform (its own build says so)" };
  if (r.outcome === "failed") return { kind: "fails", text: r.reason === "other" ? "fails to build" : `fails to build: ${r.reason}` };
  if (r.import === "deps-failed") return { kind: "broken", text: `builds in ${mins(r.seconds)}, but its dependencies don't install` };
  if (r.import !== "ok") return { kind: "broken", text: `builds in ${mins(r.seconds)}, but doesn't import` };
  if (!r.extensions) {
    // The lab can't tell a pure-Python package (docopt) from an optional extension that was skipped.
    if (/-none-any$/.test(r.wheel || "")) {
      return { kind: "pure", text: `builds in ${mins(r.seconds)} as pure Python, with no compiled extension module (if it has an optional one, that was skipped)` };
    }
    return { kind: "partial", text: `builds in ${mins(r.seconds)}, but with no compiled extension module` };
  }
  if (r.gil === "re-enabled") return { kind: "gil", text: `builds in ${mins(r.seconds)}, but importing it turns the GIL back on` };
  return { kind: "works", text: `builds from source in ${mins(r.seconds)} and imports${r.gil === "kept-off" ? ", GIL stays off" : ""}` };
}

// The PEP 503 name the tracker files packages under.
export function canonicalName(name) {
  return String(name).toLowerCase().replace(/[-_.]+/g, "-");
}

// GitHub's own hosts (github.com, gist/api.github.com, raw.githubusercontent.com): not "another host".
function githubHost(host) {
  return host === "github.com" || host.endsWith(".github.com") || host === "githubusercontent.com" || host.endsWith(".githubusercontent.com");
}

function hostHint(host) {
  const h = host.toLowerCase().replace(/^www\./, "");
  return !h || githubHost(h) ? null : { kind: "other-host", host: h };
}

const FORGES = ["gitlab.com", "codeberg.org", "bitbucket.org", "sr.ht", "git.sr.ht", "gitea.com", "sourceforge.net", "salsa.debian.org"];

// Classify an input parseRepo() rejected: a single PyPI package name, a URL on another host, or null.
export function inputHint(text) {
  const s = String(text ?? "").trim();
  if (!s || /\s/.test(s)) return null;
  const pypi = s.match(/^(?:https?:\/\/)?(?:www\.)?pypi\.org\/(?:project|simple)\/([A-Za-z0-9._-]+)/i);
  if (pypi) return { kind: "package", name: canonicalName(pypi[1]) };
  const ssh = s.match(/^(?:ssh:\/\/)?git@([A-Za-z0-9.-]+)[:/]/i);
  if (ssh) return hostHint(ssh[1]);
  // A URL with a scheme (https://, git+https://, ssh://), or one without where the first segment is a host.
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(s);
  const first = s.split("/")[0];
  if (withScheme || (s.includes("/") && /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/.test(first) && /\.[A-Za-z]{2,}$/.test(first))) {
    try {
      return hostHint(new URL(withScheme ? s.replace(/^[a-z0-9.-]*\+/i, "") : `https://${s}`).hostname);
    } catch {
      return null;
    }
  }
  // A known forge's bare domain (gitlab.com, codeberg.org) is a host; other dotted names (jaraco.net) are packages.
  const bare = s.toLowerCase().replace(/^www\./, "");
  if (FORGES.includes(bare)) return hostHint(s);
  if (githubHost(bare)) return null;
  if (!s.includes("/") && /^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$/.test(s)) {
    return { kind: "package", name: canonicalName(s) };
  }
  return null;
}

// The lab result for exactly this release on this target (label like "3.14t win-arm64"), or null: a result for
// another version says nothing about the pinned one.
export function labFor(builds, version, label) {
  if (!Array.isArray(builds)) return null;
  return builds.find((b) => b && b.target === label && b.version === version) ?? null;
}

// --- The share card: the repo on the newest Python (NEWEST_PYTHON) ---

// scripts/share_cards.py's frame and text card, which the site's link previews are drawn with; tests/site/
// check-logic.test.mjs keeps these the same as its WIDTH, HEIGHT, MARGIN, BAR, COLOURS, NAVY and AMBER.
export const CARD = { width: 1280, height: 640, margin: 80, bar: 10 };
export const CARD_COLOURS = { bg: "#f8f9fa", text: "#1a1f2c", muted: "#596579", freethreaded: "#eb6834", linux_aarch64: "#008300" };
export const NAVY = "#1f4e79";
export const AMBER = "#f2a900";
export const CARD_ADDRESS = "wheelgap.github.io/tracker/check";
const CARD_NAMES = 3; // the most blockers a card or a post names, before "and N more"
export const CARD_SUB_SIZE = 32; // share_cards.py's sub-lines: regular, 32 units
const BLOCKS = new Set(["source", "missing"]);

const andList = (items) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`);
const someNames = (names, most) => (names.length <= most ? andList(names) : andList([...names.slice(0, most), `${names.length - most} more`]));
const fixKey = (row) => `${row.name}==${row.version}`;

// Whether a file was checked for its direct requirements only (as `uvx wheelgap FILE` does): a requirements file (any
// name fileKind() reads as one: requirements/prod.txt, constraints.txt, dev.in) or a pyproject.toml looked up on PyPI.
// What they pull in isn't known, so the verdict says so and the share card is never "ready".
export function directOnly(result) {
  return Boolean(result.looked_up) && ["requirements", "pyproject"].includes(fileKind(result.lockfile));
}

// Package.skip values that are the project's own code, not a dependency installed from Git, a URL or a path: the
// project itself and workspace members. An editable counts only in a lockfile read offline (uv.lock, pylock.toml,
// pdm.lock, poetry.lock), where it's a local folder: a requirements file's `-e git+https://...` is an editable too.
function ownCode(kind, result) {
  return kind === "virtual" || kind === "workspace" || (kind === "editable" && !result.looked_up);
}

// The page's own families of platforms: one named as a whole when every platform the page knows of it is in the list.
const FAMILIES = [
  ["Linux", ["linux-x86_64", "linux-aarch64"]],
  ["Alpine Linux", ["musl-x86_64", "musl-aarch64"]],
  ["macOS", ["macos-arm64", "macos-x86_64"]],
  ["Windows", ["win-amd64", "win-arm64"]],
];
// Platforms in the page's words, in its order: by their labels ("Linux x86_64 and Windows on ARM"), or with `whole`,
// a family the list has every platform of by its name ("Linux and Windows on ARM"), which is just as true and shorter.
function platformsText(platforms, whole = false) {
  const names = Object.fromEntries(PLATFORMS);
  const parts = [];
  for (const [family, members] of FAMILIES) {
    const here = members.filter((p) => platforms.includes(p));
    if (whole && here.length === members.length) parts.push(family);
    else parts.push(...PLATFORMS.map(([p]) => p).filter((p) => here.includes(p)).map((p) => names[p]));
  }
  return andList(parts);
}

// The card for the result's NEWEST_PYTHON targets, or why there's none. One of:
// - {kind: "unchecked", python}: the check didn't include that Python, so the page offers to add it.
// - {kind: "none", python, note}: nothing that can be said for sure (unknowns only, a lock whose requires-python leaves
//   it out, packages that weren't checked): `note` says why.
// - {kind: "blocked" | "ready", python, repo, eyebrow, colour, headline, emphasis, lines, address, blockers, platforms,
//   failing, checked}: the card, worded as the Python 3.15 page's project cards (build_python315_page.py). "blocked"
//   when a package has no wheel (`source` or `missing`) on a counted target of that Python. Where the project still
//   installs from wheels on some of them, its headline says where it can't (`failing`). `blockers` names only those
//   packages: first the ones `ranks` ranks (canonical name -> PyPI download rank, from the tracker's package files),
//   most downloaded first, so the names people know lead; then the rest, most targets blocked first, then by name.
//   `checked` says on which platforms (for the page: the card itself doesn't list them). "ready" only when that
//   Python's view is clean as renderVerdict()'s isClean is, and stricter: every target counted, no unknown cell, no
//   package left unchecked (a private index's, another index's, one from Git, a URL or a path), and a file that gives
//   the whole dependency tree, not only its direct requirements (directOnly()).
// `measure` (text, kind, size), as cardLayout() takes it, decides what fits on one line of the card: how many blockers
// the first line names (3 at most), and whether a second line naming platforms fits. Without it, everything fits.
export function pythonCard(result, repoName, fixes = null, measure = null, ranks = {}) {
  const python = NEWEST_PYTHON;
  const targets = result.targets.filter((t) => t.python === python);
  if (!targets.length) return { kind: "unchecked", python };
  const none = (why) => ({ kind: "none", python, note: `No Python ${python} card: ${why}.` });
  if (privatePyprojectReason(result)) return none(`${result.lockfile} wasn't checked`);
  if (!result.packages) return none("no packages were checked");
  if (result.outside_lock.includes(python)) {
    return none(`${result.lockfile} only allows Python ${result.requires_python}, so there's nothing to check on ${python}`);
  }
  const counted = targets.filter((t) => !targetOutsideLock(result, t) && !result.unknown_environments?.[t.label]);
  const platforms = PLATFORMS.map(([p]) => p).filter((p) => counted.some((t) => t.platform === p));
  const platformOf = Object.fromEntries(counted.map((t) => [t.label, t.platform]));
  const fits = (text) => !measure || measure(text, "regular", CARD_SUB_SIZE) <= CARD.width - 2 * CARD.margin;
  const card = (kind, colour, headline, lines, extra) => ({
    kind, python, repo: repoName, eyebrow: `Python ${python}`, colour, headline, emphasis: repoName, lines,
    address: CARD_ADDRESS, platforms, checked: `Checked on ${platformsText(platforms)}`, ...extra,
  });

  const byName = new Map();
  for (const row of result.rows) {
    const labels = counted.map((t) => t.label).filter((l) => BLOCKS.has(row.statuses?.[l]) && row.gaps.includes(l));
    if (!labels.length) continue;
    const key = canonicalName(row.name);
    if (!byName.has(key)) byName.set(key, { name: row.name, labels: new Set(), rows: [] });
    const b = byName.get(key);
    for (const l of labels) b.labels.add(l);
    b.rows.push({ row, labels });
  }
  if (byName.size) {
    const rank = (b) => (Number.isInteger(ranks?.[canonicalName(b.name)]) ? ranks[canonicalName(b.name)] : Infinity);
    const blockers = [...byName.values()].sort((a, b) => (rank(a) - rank(b) || 0)
      || b.labels.size - a.labels.size || a.name.localeCompare(b.name));
    const n = blockers.length;
    const failing = platforms.filter((p) => blockers.some((b) => [...b.labels].some((l) => platformOf[l] === p)));
    // Where it installs from wheels on some of the platforms, where it can't; on every one, no qualifier.
    const where = failing.length < platforms.length ? ` on ${platformsText(failing, true)}` : "";
    // A blocker counts as fixed only when a newer release has a wheel for every target it blocks, without dropping
    // one it has elsewhere (`found`; a `loses` target isn't a fix).
    const fixed = blockers.filter((b) => b.rows.every(({ row, labels }) => {
      const fix = fixes?.[fixKey(row)];
      return fix && labels.every((l) => Object.hasOwn(fix.found || {}, l));
    })).length;
    // The first line never wraps: as many names as fit on it, else only how many there are.
    let first = null;
    for (let most = Math.min(CARD_NAMES, n); most > 0 && !first; most--) {
      const text = `Blocked by ${someNames(blockers.map((b) => b.name), most)}`;
      if (fits(text)) first = text;
    }
    const lines = [first ?? `Blocked by ${n} ${n === 1 ? "package" : "packages"}`];
    if (fixed) {
      const who = n === 1 ? "It has" : fixed === n ? (n === 2 ? "Both have" : `All ${n} have`) : `${fixed} of them ${fixed === 1 ? "has" : "have"}`;
      lines.push(`${who} a Python ${python} wheel in a newer release`);
    } else if (n === 1) {
      // No wheel where it blocks, and its lookup found none in a newer release: said for those platforms, or plainly
      // when they're every platform the page knows.
      const [b] = blockers;
      const fix = b.rows.length === 1 ? fixes?.[fixKey(b.rows[0].row)] : null;
      const none315 = fix && b.rows[0].labels.every((l) => !Object.hasOwn(fix.found || {}, l) && !(fix.loses || []).includes(l));
      const its = platforms.filter((p) => [...b.labels].some((l) => platformOf[l] === p));
      const text = its.length === PLATFORMS.length
        ? `It has no Python ${python} wheel yet`
        : `It has no Python ${python} wheel for ${platformsText(its, true)} yet`;
      if (none315 && fits(text)) lines.push(text);
    }
    return card("blocked", CARD_COLOURS.freethreaded, `${repoName} can't install from wheels on Python ${python}${where}`, lines,
      { blockers: blockers.map((b) => b.name), failing });
  }

  if (targets.some((t) => targetOutsideLock(result, t))) return none(`${result.lockfile} isn't locked for every Python ${python} target picked`);
  if (counted.length < targets.length) return none(`the lock's environments don't say whether every Python ${python} target is covered`);
  const labels = counted.map((t) => t.label);
  const unknown = new Set(result.rows.filter((r) => labels.some((l) => r.statuses?.[l] === "unknown" || (r.unknown || []).includes(l))).map((r) => r.name)).size;
  if (unknown) {
    return none(`${unknown} ${unknown === 1 ? "package" : "packages"} couldn't be checked on Python ${python}, so this page can't say whether it installs from wheels there`);
  }
  const notChecked = (result.private || []).length;
  if (notChecked) {
    return none(`${notChecked} ${notChecked === 1 ? "package wasn't" : "packages weren't"} checked (${notChecked === 1 ? "its" : "their"} index isn't known to be PyPI)`);
  }
  if ((result.extra_indexes || []).length) return none(`${result.lockfile} also installs from ${andList(result.extra_indexes)}, which this page doesn't read`);
  // renderVerdict()'s note: what a requirements file or pyproject.toml pulls in isn't known.
  if (directOnly(result)) {
    return none(`only the direct requirements in ${result.lockfile} were checked, not the whole dependency tree (a lockfile such as uv.lock gives that)`);
  }
  const skipped = (result.skipped || []).filter((name) => !(result.private || []).includes(name));
  if (skipped.length && !(Array.isArray(result.skipped_kinds) && result.skipped_kinds.every((k) => ownCode(k, result)))) {
    return none("some dependencies come from Git, a URL or a path, not an index, and may be built when they're installed");
  }
  const clean = labels.every((l) => {
    const c = result.per_target?.[l];
    return c && c.wheel > 0 && c.source + c.missing + c.unknown === 0;
  });
  if (!clean) return none(`not every Python ${python} target has a package with a wheel to count`);
  return card("ready", CARD_COLOURS.linux_aarch64, `${repoName} installs from wheels on Python ${python}`,
    [`Every dependency has a wheel on ${platformsText(platforms)}`], { blockers: [], failing: [] });
}

// The card's text, for its <img>'s alt: the same words, in the same order.
export function cardAlt(card) {
  return `${[card.eyebrow, card.headline, ...card.lines, card.address].join(". ")}.`;
}

// The post for a card, before its link: the Python 3.15 page's post_text() shape, ending " Check yours:". The first
// that is at most `room` long, as `length` counts (code points by default), of: the blockers named 3, 2 or 1 at a
// time, then how many there are, then the headline alone; for a ready card, its platforms by label, by family, then
// how many. Then a question that claims nothing. null when not even that fits.
const codePoints = (text) => [...text].length;
export function postText(card, room, length = codePoints) {
  const tail = " Check yours:";
  const say = [];
  if (card.kind === "ready") {
    const lead = `${card.repo} installs from wheels on Python ${card.python} on`;
    say.push(`${lead} ${platformsText(card.platforms)}.`, `${lead} ${platformsText(card.platforms, true)}.`);
    if (card.platforms.length > 1) say.push(`${lead} ${card.platforms.length} platforms.`);
  } else {
    const n = card.blockers.length;
    const lead = `${card.headline} yet`;
    for (let most = Math.min(CARD_NAMES, n); most > 0; most--) say.push(`${lead}: blocked by ${someNames(card.blockers, most)}.`);
    say.push(`${lead}: blocked by ${n} ${n === 1 ? "package" : "packages"}.`, `${lead}.`);
  }
  say.push(`Can it install from wheels on Python ${card.python}?`);
  return say.map((text) => `${text}${tail}`).find((text) => length(text) <= room) ?? null;
}

// X's and Bluesky's limits. X counts any link as 23 characters and takes it in its own `url` parameter (it adds a space
// before it); it counts a character as 1 in its Latin and punctuation ranges and as 2 elsewhere (twitter-text's
// weighting). Bluesky counts graphemes (code points here, close enough for this text) and takes the link in the text.
export const X_LIMIT = 280;
export const X_LINK = 23;
export const BLUESKY_LIMIT = 300;
const X_LIGHT = [[0x0, 0x10ff], [0x2000, 0x200d], [0x2010, 0x201f], [0x2032, 0x2037]];
export function xLength(text) {
  return [...text].reduce((n, c) => n + (X_LIGHT.some(([lo, hi]) => c.codePointAt(0) >= lo && c.codePointAt(0) <= hi) ? 1 : 2), 0);
}

// Each site's post, {text, url}, naming as many blockers as its own limit leaves room for beside the link. `urls` are
// shareUrls(), the one that runs the same check first: X counts any of them as 23, so it takes that one. Bluesky takes
// it too when any text fits beside it. A shorter link checks something else (another file, ref or platforms), so it
// only ever goes with the question that claims nothing; the last (the page's own address) always leaves room for that.
export function postTexts(card, urls) {
  const x = { text: postText(card, X_LIMIT - 1 - X_LINK, xLength), url: urls[0] };
  const same = postText(card, BLUESKY_LIMIT - 1 - codePoints(urls[0]));
  if (same) return { x, bluesky: { text: same, url: urls[0] } };
  const question = `Can it install from wheels on Python ${card.python}? Check yours:`;
  const url = urls.slice(1).find((u) => codePoints(question) + 1 + codePoints(u) <= BLUESKY_LIMIT) ?? CHECK_URL;
  return { x, bluesky: { text: question, url } };
}

// The links a post can carry, the one that runs this result's check again first: the repo, ref, file, Pythons and
// platforms, with lock= only when the file isn't the one the page picks by itself (`defaultLock`, as badgeMarkdown()
// leaves it out). Then, for a site that counts the whole link, shorter ones: without the file, the repo on the newest
// Python alone, and the page's own address.
export function shareUrls(repo, result, defaultLock = null) {
  const pythons = sortPythons(result.targets.map((t) => t.python));
  const platforms = PLATFORMS.map(([p]) => p).filter((p) => result.targets.some((t) => t.platform === p));
  const lockfile = result.lockfile === defaultLock ? null : result.lockfile;
  return [...new Set([
    `${CHECK_URL}?${toQuery({ repo, lockfile, pythons, platforms })}`,
    `${CHECK_URL}?${toQuery({ repo, pythons, platforms })}`,
    `${CHECK_URL}?${toQuery({ repo: { owner: repo.owner, name: repo.name }, pythons: [NEWEST_PYTHON] })}`,
    CHECK_URL,
  ])];
}

// "Post on X" and "Post on Bluesky", from postTexts(): X takes the link on its own, Bluesky after the text.
export function postLinks(posts) {
  const enc = encodeURIComponent;
  return {
    x: `https://x.com/intent/post?text=${enc(posts.x.text)}&url=${enc(posts.x.url)}`,
    bluesky: `https://bsky.app/intent/compose?text=${enc(`${posts.bluesky.text} ${posts.bluesky.url}`)}`,
  };
}

export function cardFilename(repo, python) {
  return `wheelgap-${repo.owner}-${repo.name}-python-${python}.png`;
}

// share_cards.py's wrap(): text in lines no wider than width (a word wider than that gets a line of its own).
function wrapText(measure, text, kind, size, width) {
  const lines = [];
  for (const word of text.split(/\s+/).filter(Boolean)) {
    if (lines.length && measure(`${lines.at(-1)} ${word}`, kind, size) <= width) lines[lines.length - 1] += ` ${word}`;
    else lines.push(word);
  }
  return lines;
}

// What to draw for a card, in its 1280x640 units, as share_cards.py's _frame() and _text_card() lay it out. `measure`
// (text, kind, size) gives a text's width in the font kind ("bold", "regular", "mono" or "mono-bold") at that size.
// Each item is {type: "rect", x, y, w, h, colour}, {type: "logo", x, y, size} (site/favicon.svg, size units square) or
// {type: "text", x, y, text, kind, size, colour, baseline} ("top", "middle" or "alphabetic": Pillow's la, lm and ls).
// Unlike the CI cards, a repo's name can be any length: the headline gets smaller until its longest word fits, and the
// text smaller until it all fits above the address.
export function cardLayout(card, measure) {
  const { width: W, height: H, margin: M, bar: BAR } = CARD;
  const text = (x, y, t, kind, size, colour, baseline = "top") => ({ type: "text", x, y, text: t, kind, size, colour, baseline });
  const ops = [
    { type: "rect", x: 0, y: 0, w: W, h: H, colour: CARD_COLOURS.bg },
    { type: "logo", x: M, y: 34, size: 44 },
    text(M + 56, 56, "wheel", "mono-bold", 30, NAVY, "middle"),
    text(M + 56 + measure("wheel", "mono-bold", 30), 56, "gap", "mono-bold", 30, AMBER, "middle"),
    text(M, H - BAR - 34, card.address, "mono", 24, CARD_COLOURS.muted, "alphabetic"),
    { type: "rect", x: 0, y: H - BAR, w: W, h: BAR, colour: NAVY },
  ];
  const width = W - 2 * M;
  const room = H - BAR - 96 - 118;
  const eyebrowH = 30 + 26;
  const plan = (size, subSize) => {
    let lines = wrapText(measure, card.headline, "bold", size, width);
    const widest = Math.max(...lines.map((l) => measure(l, "bold", size)));
    if (widest > width) { // one word (a long repo name) wider than the card: smaller, until it fits
      size = Math.max(12, Math.floor((size * width) / widest));
      lines = wrapText(measure, card.headline, "bold", size, width);
    }
    const subs = card.lines.flatMap((t) => wrapText(measure, t, "regular", subSize, width));
    const headLh = Math.round(size * 1.16);
    const subLh = Math.round(subSize * 1.44);
    const total = eyebrowH + headLh * lines.length + (subs.length ? 28 + subLh * subs.length : 0);
    return { size, lines, subSize, subs, headLh, subLh, total };
  };
  // share_cards.py's fit(): the largest size at which the headline takes at most 3 lines; then, only if the whole
  // card doesn't fit, smaller headline and sub-line sizes.
  const sizes = [68, 64, 60, 56, 52, 48];
  let p = sizes.map((s) => plan(s, 32)).find((q) => q.lines.length <= 3) ?? plan(48, 32);
  for (const [s, sub] of [[44, 32], [40, 30], [36, 28], [32, 26], [28, 24]]) {
    if (p.total <= room) break;
    p = plan(Math.min(s, p.size), sub);
  }
  let y = 118 + Math.max(0, Math.floor((room - p.total) / 2));
  ops.push(text(M, y, card.eyebrow.toUpperCase(), "mono-bold", 30, card.colour));
  y += eyebrowH;
  const emphasis = card.headline.startsWith(card.emphasis) ? card.emphasis.split(/\s+/).length : 0;
  let word = 0;
  for (const line of p.lines) {
    let x = M;
    const parts = line.split(" ");
    parts.forEach((part, i) => {
      const t = i === parts.length - 1 ? part : `${part} `;
      ops.push(text(x, y, t, "bold", p.size, word < emphasis ? card.colour : CARD_COLOURS.text));
      x += measure(t, "bold", p.size);
      word += 1;
    });
    y += p.headLh;
  }
  y += 28;
  for (const line of p.subs) {
    ops.push(text(M, y, line, "regular", p.subSize, CARD_COLOURS.muted));
    y += p.subLh;
  }
  return ops;
}
