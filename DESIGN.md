# Design

`xwa-drydock` turns a GOG installer of X-Wing Alliance into an installed XWAU or
TFTC folder. Python 3.11+, standard library only, Linux only, no root.

## Folders

```text
<root>/                       default ~/Games/xwing-alliance, setting "root"
  vanilla/                    the untouched game, made by "extract"
  XWAU2025/                   one folder for each full mod, named by its ModId
  TFTC-R/
  OpenXWA/<version>/          game/ and tools/ of one OpenXWA build
  downloads/                  packages. Versions that share a file name get a folder each
  pilots/<name>-<time>/       pilots of removed mods
  .xwa-drydock.lock             held while something changes in <root>
  .<name>.partial-<id>/       holds a marker file and <name>/, which is being built
  .<name>.previous-<id>/      a folder being replaced, for a moment
  .<name>.previous-keep-<time>/   the same, when --reinstall keeps it
```

An installed folder has `.xwa-drydock.json`: what was installed in it, in order.

## Rules every module follows

1. A mod folder is always built in a `.partial-` folder next to it, and renamed
   into place at the end. A mod folder that is a link is never replaced. Nothing edits an installed folder or `vanilla`.
2. Every path from a package, script or mod list goes through `GameTree` or
   `safe_name`. Nothing else joins such a path.
3. Names are matched ignoring case. A new file goes into the folder that
   already exists. Existing files are never renamed to change their case.
4. `/` and `\` both separate path segments in packages and scripts.
5. No mod name, version, hash or component name is in the code.
6. Unknown input stops with an `XwaError` that names the file, line and reason.
7. Text from outside is shown through `ui.clean`.
8. stdout has results only. Messages and progress go to stderr, by `Reporter`.

## Modules

| Module | Holds |
|-|-|
| `models`, `errors`, `ui` | shared types, errors, output |
| `catalogue` | reads mod lists, follows ModPacks, caches them |
| `resolve` | finds a mod by name, works out the prerequisite chain |
| `table` | plain-text tables |
| `net` | HTTP: small documents, sizes, resumable downloads, SHA-256 |
| `paths` | `GameTree`, `safe_name`, `split_path` |
| `disk` | free space, copying with reflinks |
| `pe` | version number of a Windows program |
| `game` | is this folder the game, and is it unmodified |
| `package` | reads a mod package and its component zips |
| `components` | which components are selected |
| `rtf` | the plain text of a license or readme |
| `patch202` | the `.202` format |
| `textedit` | edits of text and ini files |
| `engine` | checks a selection, then installs it into a folder |
| `config`, `state` | settings; the record in an installed folder; lock |
| `gog` | runs innoextract |
| `workflow` | plans and runs installs |
| `websites` | names the teams' websites, and opens them in the browser |
| `openxwa` | OpenXWA download and import |
| `remove` | deletes installed and imported mods, the game, OpenXWA builds and packages |
| `cli` | arguments and commands |
| `menu` | the numbered menu, when there is no command |

## Interfaces

```python
# catalogue.py
def parse_document(data: bytes, url: str) -> tuple[list[Mod], list[str], list[str]]
    # mods, ModPacks URLs, problems. JSON keys are matched ignoring case: one
    # published list has "mods", another "Mods". A bad entry becomes a problem
    # and is left out; bad JSON raises XwaError.
def load_catalogue(url: str, cache_dir: Path, *, offline: bool = False, reporter: Reporter) -> Catalogue
    # Follows ModPacks (relative URLs too, each once, at most 5 levels and 50
    # lists). A list that can't be fetched falls back to its cached copy, with
    # a problem that says so. No copy: a problem for a pack, XwaError for the
    # first list. Mods with the same ModId (ignoring case) are merged: the
    # first one's details, and the versions it doesn't have yet.
def download_url(version: ModVersion) -> str
    # First source for linux, else first without a platform, else XwaError.
    # URL ending in "/" (or "\"): append the quoted file name.

# resolve.py
def find(catalogue, text: str) -> ModVersion
    # "ModId" (newest version) or "ModId@Version", ignoring case. Unknown:
    # XwaError with near matches.
def newest(mod: Mod) -> ModVersion          # by parsed Date, then list order
def chain(catalogue, target: ModVersion) -> list[ModVersion]
    # Everything that must be installed, first to last, target included.
    # An empty prerequisite version means any: take the newest. When that is
    # the same mod, the newest version older than the target itself. Cycles and
    # missing prerequisites raise XwaError.

# table.py
def render(headers: list[str], rows: list[list[str]], right: set[int] = ()) -> str

# net.py       every request sends a User-Agent and accepts http/https only
def fetch(url: str, *, etag="", modified="", timeout=30, limit=16*1024*1024) -> Response | None
    # Response(body: bytes, etag: str, modified: str, url: str). None on 304.
def remote_size(url: str, timeout=10) -> int | None     # HEAD. Never raises.
def sha256_file(path: Path, reporter: Reporter, label="Checking") -> str
def download(url: str, target: Path, *, sha256: str, reporter: Reporter) -> bool
    # True when it was verified against a hash, and says so. Writes <target>.part and
    # <target>.part.json (url, ETag, Last-Modified, total), resumes with
    # Range/If-Range, retries dropped connections, checks the size and the
    # hash, then renames. An existing target is checked and used; one with a
    # wrong hash raises DownloadError, and is not deleted. A .part with a wrong hash
    # is deleted. Checks free space first when the size is known.

# paths.py
def split_path(text: str) -> list[str]
    # Splits at / and \, drops empty and "." segments. UnsafePathError for
    # "..", an absolute path, a drive letter or ":", NUL and control characters,
    # %NAME% variables, and segments of only dots or spaces.
def safe_name(text: str) -> str         # one segment, no leading dot; for ModId, file names
class GameTree:
    def __init__(self, root: Path)      # root must exist; it is resolved
    root: Path
    def resolve(self, rel: str, *, allow_root=False) -> Path
        # Where rel is, or where it would be created. Each segment ignoring
        # case (an exact match wins), using cached listings. A symlink that
        # leads outside root raises UnsafePathError. The root itself raises
        # unless allow_root.
    def is_file(self, rel) -> bool
    def is_dir(self, rel) -> bool       # "" is the root
    def files(self, rel: str) -> list[str]           # names of files in a folder
    def make_dir(self, rel: str) -> Path             # parents too
    def prepare_file(self, rel: str) -> Path         # makes the parents, returns the path to write,
                                                     # records it in the cache. A folder there: PackageError
    def remove_file(self, rel) -> bool               # False when there was none
    def remove_dir(self, rel) -> bool
    def move(self, source: str, target: str) -> None # file or folder. Onto itself in another
                                                     # case: nothing. Replaces a file. A folder
                                                     # target that exists: PackageError. One inside
                                                     # the other: PackageError
    def forget(self, path: Path | None = None) -> None
def case_duplicates(root: Path) -> list[list[Path]]
def backslash_names(root: Path) -> list[Path]

# disk.py
def free_space(path: Path) -> int       # of the file system of path or its nearest existing parent
def tree_size(root: Path) -> int
def supports_reflink(folder: Path) -> bool           # tries it, leaves nothing behind
def copy_tree(source: Path, target: Path, reporter: Reporter, label: str) -> None
    # target must not exist. Reflinks (FICLONE) when it can. Keeps times, makes
    # everything writable by the owner, copies what file links point to, refuses folder links and
    # special files. Never hard links.

# pe.py
def product_version(path: Path) -> str | None        # string ProductVersion, else the fixed one. Never raises
def same_version(a: str, b: str) -> bool             # "2.02.00" == "2, 2, 0, 0"

# game.py
REQUIRED_VERSION = "2.02.00"
def missing_files(folder: Path) -> list[str]
def version(folder: Path) -> str | None
def modded_by(folder: Path) -> str | None            # "Hooks.ini" or "XWAUVersion.txt" when present
def check_vanilla(folder: Path) -> None              # XwaError with the reason
def find_game(folder: Path, depth: int = 3) -> Path | None

# package.py
class Package:                                       # a context manager
    def __init__(self, path: Path)                   # PackageError unless script.nsi and Package.json are there
    info: PackageInfo                                # name, version, requirements, groups, flags
    def component(self, key: str) -> Component | None    # looked up ignoring case, cached
    component_bytes: int                             # size of all component zips in the package
class Component:                                     # script: list[ScriptLine(number, text)], patches: dict[str, bytes],
                                                     # files: list[FileEntry(path, mode, size, mtime, name)], zip_size, install_size
    def open(self, entry: FileEntry) -> BinaryIO
def is_package(path: Path) -> bool
def extract_plain_zip(path: Path, target: Path, reporter) -> None

# components.py
@dataclass class Choice: item, group, selected: bool, locked: bool, hidden: bool, component: Component | None
def choices(package: Package) -> list[Choice]        # defaults, in Package.json order
def change(choices, turn_on: list[str], turn_off: list[str]) -> None      # in place; XwaError on a bad key
def review(package, choices) -> list[str]            # warnings: missing zips, tiny share, odd defaults

# patch202.py
def parse(data: bytes) -> Patch202                   # target, records, comment. PackageError if cut short
def apply(patch: Patch202, content: bytearray) -> None   # all or nothing

# textedit.py
class TextFile / IniFile

# engine.py
def preflight(package: Package, choices: list[Choice]) -> None
    # Before anything is copied: every path, command, argument count, index and
    # patch name of the selected components. Lists all problems in one PackageError.
def check_requirements(package, folder: Path) -> list[str]       # the ones that fail
def install(package, choices, folder: Path, reporter, log: Callable[[str], None]) -> None

# config.py
@dataclass class Config: root: Path; vanilla: Path | None; catalogue_url: str; path: Path (the file);
                         last_played: str | None (version of an OpenXWA build)
def load(path: Path | None = None) -> Config         # $XDG_CONFIG_HOME/xwa-drydock/config.json
def with_overrides(config, *, root, list_url) -> Config    # options and environment; never saved
def save(config) -> None
def cache_dir() -> Path                              # $XDG_CACHE_HOME/xwa-drydock

# state.py
@dataclass class Layer: mod_id, version, kind, file_name, sha256, verified: bool, components: list[str], date: str
@dataclass class Installed: folder: Path; layers: list[Layer]
    current: Layer                                   # the last layer that isn't an add-on
def read(folder) -> Installed | None                 # None when it isn't ours or isn't complete
def write(folder, layers) -> None                    # atomic
def scan(root) -> list[Installed]                    # hidden folders are left out
@contextmanager def lock(root)                       # flock; XwaError when another run holds it
def recover(root, reporter) -> None                  # under the lock; see "Interrupted installs"

# gog.py
def find_innoextract() -> str                        # XwaError that says how to get it
def extract(installer: Path, target: Path, reporter) -> None

# workflow.py
def make_plan(...), run_plan(...)
```

## Mod packages

A package is a zip with `script.nsi`, `Package.json` and component zips. An
item with the key `X` installs `X.zip`. JSON keys are matched ignoring case.
Zip entries that are stored are read in place through a window on the file.
Compressed ones are first copied to a temporary file next to the package,
because reading a zip inside a compressed entry needs many slow seeks.

`IsFixed` locks the default. A `IsSwitch` group is one choice: if several items
are selected by default, the last one counts, and there is a warning. A group
whose `VisibilityKey` is `hide` isn't shown by the original installer. Its items
are installed by their defaults like any others, and are marked as hidden. The
real packages keep most of their content in such groups. A selected item whose zip is missing gets a
warning, and stops an unattended install.

Package.json also has `Requirements`: Name, Description, FileName, Method,
Parameters. Methods are FileMustExist, FileMustNotExist, and
{All,One}Line{,s}Must{,Not}{Exist,Match} (AllLines..., OneLine...): every, or
at least one, of Parameters is equal to a line (ignoring case) or matches one
as a regular expression (ignoring case); Not is the opposite of the whole
result. No parameters: passes. A missing file has no lines. An unknown method
is an error. `ValidateXWingDirectory`, `ValidateTieFighterDirectory` and
`ValidateXWingVsTieFighterDirectory` ask for other games' folders, which this
tool doesn't handle: a warning.

`License.rtf` and `Readme.rtf` are shown as plain text by `rtf`, which keeps only the
text. An interactive installation asks to agree to each different license, after the
download, because the license is in the package. A document that can't be read is no reason to
stop. Of the components, only those that aren't fixed are shown, unless the user asks for all.

## Installing a component

1. Files, in zip order. A first folder `OverwriteOn` or `OverwriteIfNewer`
   isn't part of the path. `OverwriteIfNewer` keeps an existing file unless the
   package's is newer. Zip times are local time. The file gets the zip's time.
2. The script. Lines are Windows-1252, or UTF-16 with a byte order mark. Empty lines, and lines that start with
   `;`, `#` or `//`, are skipped. Arguments are separated by white space; one in
   double quotes can have spaces, and `""` in it is a quote. Command names are
   exact, and the number of arguments must be exact.

Edits by `ApplyPatch`, line and ini commands are kept in memory and written
after the last component, as in the original installer. A file is read when it
is first edited. Before a command renames, moves, copies or deletes a file or
folder with pending edits, those edits are written. If a later component
brings a file that has pending edits, the edited one stays, with a warning.

| Command | Arguments | Behaviour here |
|-|-|-|
| CreateDirectory | path | |
| RenameDirectory | from, to | nothing when `from` is missing |
| ReplaceDirectory | from, to | removes `to` first; nothing when `from` is missing |
| CopyDirectory | from, to | merges into `to`, overwrites; nothing when `from` is missing |
| DeleteDirectory | path | nothing when missing |
| ApplyPatch | patch, target | the `.202` at the top of the component |
| AppendLine | file, line | creates the file |
| InsertLine | file, index, line | index from 0; empty lines are added when the file is short |
| ReplaceLine | file, index, line | same |
| RemoveLineText | file, text | every line equal to text, ignoring case |
| DeleteLine | file, index | nothing when the file is shorter |
| ...IfExist | same | the five above, only when the file exists |
| SetConfigLine | file, key, value | before the first section. `key = value`; replaces the first line with the key, else adds one |
| SetConfigSectionLine | file, section, key, value | makes the section |
| ClearSection | file, section | removes the section |
| CopySection | from, file, to | replaces the lines of `to`; nothing when `from` is missing |
| AddSectionLine | file, section, line | makes the section |
| RemoveSectionLinesBeginningWith | file, section, prefix | ignoring case |
| RenameFile | from, to | replaces `to`; nothing when `from` is missing |
| CopyFile | from, to | keeps the time; error when `from` is missing |
| DeleteFile | path | nothing when missing |
| CopyFilesWithExtension | from, to, ext | files directly in the folder; "" or "." is the game folder; the dot in ext is optional |
| MoveFilesWithExtension | from, to, ext | same |
| DeleteFilesWithExtension | folder, ext | deletes in `folder`, and logs each file |
| CreateDesktopShortcut | name, target, args, icon | logged and skipped |

`CreateDirectory`, `CopyDirectory` and `CopyFile` are logged and skipped when
their last argument starts with `%UserProfile%\`: the real packages keep a second
copy of the pilots there. Every other path with a variable is refused, also in
commands that move or delete.

A file of an ini command without an extension gets `.ini`. Text and ini files
keep their bytes, line ends and section order; new lines use the file's line
end, or CR LF in a new file. A command that does "nothing" says so in the log.

## Interrupted installs

`run` takes the lock, then `recover` cleans up after an interrupted run:

- `.partial-` folders are deleted. The marker file `.xwa-drydock-partial` in them,
  written first and deleted last, shows that they are ours. A folder without it
  is left alone, unless it is empty.
- `.previous-` folder with its real folder missing: renamed back. With a
  complete real folder there: deleted, or renamed to `.before-` when it is one to keep.

A step ends with: write `.xwa-drydock.json` in the built folder, sync, rename
the old folder to `.previous-`, rename the built folder into place, delete
the previous one. `--reinstall` of a full mod keeps the old folder as
`<name>.before-<time>`, because it can hold pilots.

`play` starts the build that was played last, which the setting `last_played` keeps. Before that, or when that build
is gone, it is the newest one with an importer, as that one can play what it makes. The menu lists only builds, with
this one as number 1. `--mod` locks the choice of mods in OpenXWA's options, so `play` adds it only for a named mod.

## Removing

`remove` takes, by name, only: what `state.scan` finds in the root, packages in `downloads`, `<root>/vanilla` when
it has the game, builds of OpenXWA in the root, and folders in OpenXWA's default mods folder whose `mod.yaml` begins
with the importer's own line. A game elsewhere and mods made by hand are the user's.

It refuses a link, a folder with the untouched game in it, and a folder with an imported mod in it: OpenXWA's mods
folder can be set to an installed folder. Under the lock, the pilots (`*.plt`) are copied to
`pilots`, the folder is renamed to `.previous-`, and then deleted. So `recover`
brings it back or finishes the job after an interrupted run. The game, builds and imports have no record
of this tool. They are moved into a `.partial-` folder beside them instead, which `recover` deletes. For imports
that is in OpenXWA's mods folder, which `remove` checks too.

## The menu

The menu only shows and asks. Whatever changes something is a normal command line, which
is shown and given to `cli.main`, so checks, questions and messages are the same. After a
command or a problem the menu goes on. Only visiting a website isn't a command. The end of the input quits it.
Without a terminal there is no menu, and a missing command stays an error.

`root` in the settings is changed only by the command `root`. Nothing is moved: the
untouched game keeps its own setting. The home folder, `/`, and folders in the game or in a mod
are refused.

## The preview

`install --dry-run` shows the path of each download and of each installed mod, and the folders as they will be.
Packages that are downloaded already are also checked, as before an installation.

## The websites of the teams

Each mod in the mod list has a `Url` and a `Company`. `install` and `download` show them in a notice
before the first download, and `install` again at the end. `openxwa install` does the same with
OpenXWA's page. The notice names the teams whose packages this run installs, not those of mods that are
installed already. A team is a `Company`, and its first mod in the chain gives the address.

The question before a download has two answers: open the websites and download, or cancel. Who has been to
them in the same run, by the menu, gets a plain yes or no. The browser opens with `xdg-open`, with
at most `websites.MOST_TABS` addresses. Over SSH or without a display, the addresses are shown instead. A
browser that doesn't open never stops an installation. With `--yes`, `--dry-run`, or when stdin isn't a
terminal, nothing opens. A `Url` that isn't http or https is a problem of the mod list, and is neither shown
nor opened.

## Which folder a package goes into

A full package makes a new folder named by its ModId, from `vanilla` or from
the folder whose current layer is the prerequisite. Update, add-on and patch
packages replace the folder whose current layer is their prerequisite with an updated copy.
`--name` puts the result of the last step in a new folder instead. Steps before
it that would change the same installed folder go there too.

## OpenXWA

`openxwa install` reads the latest regular release from GitHub's API and takes
two Linux packages of the same version: the game and the modding tools. The
tools have `xwa_mod_import`, which runs the same import as the Mods tab.
`--channel development` takes the "development" release. A release without the tools gets a warning.
The import uses the last installed build that has them.
The importer needs the graphics card, but no window. Without a display it gets
`SDL_VIDEO_DRIVER=offscreen`. An import whose `mod.yaml` says `complete: false` is
continued with `--replace`, which keeps its finished work.
The importer doesn't say how far it is, so there is no percentage. Its steps are listed in
`openxwa.STEPS`, and the headings in its `import.log` show which one it is doing. A step that
isn't in the list is shown without a number. Its messages stay in the log.
