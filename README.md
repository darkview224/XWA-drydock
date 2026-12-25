# xwa-drydock

*Refits X-Wing Alliance with the big mods, and gets it flying on Linux.*

**This tool is for Linux only.** On Windows, use the installers of the mods themselves.

A drydock is where a ship goes in as it is and comes out refitted. Here the ship is
your own copy of *Star Wars: X-Wing Alliance* from GOG. It leaves with the X-Wing
Alliance Upgrade (XWAU), the TIE Fighter Total Conversion (TFTC) or Embers of the Empire on
board, ready to fly in OpenXWA. It needs neither Wine nor root, and runs in a terminal, also over SSH.

## The mods, and the people who make them

**The mods are the reason to be here.** Everything new that you will see and fly was made by these
teams, for free, over many years. Visit them before you install: their sites have the
news, guides, pictures and credits.

The tool takes you there too. In the menu, the website is the first choice for each mod. If you haven't
been there when you start a download, the tool opens it first, so that you have something good to read while
you wait.

### X-Wing Alliance Upgrade (XWAU)

**➜ [www.xwaupgrade.com](https://www.xwaupgrade.com/)**

A mod by fans, for fans, that began more than 26 years ago as better ship models, and now
leaves barely any part of the game untouched: detailed new ships, cockpits, effects,
backdrops and sounds. It is also the foundation that the other mods here are built on. Its site
has the news, a showcase of the models, and the forum, where you can say hello and thank the team.

### TIE Fighter Total Conversion (TFTC)

**➜ [TIE Fighter Total Conversion](https://sites.google.com/view/tie-fighter-total-conversion)**

The 1994 classic *TIE Fighter*, rebuilt in the X-Wing Alliance engine on top of XWAU. **Classic** has
all 13 original tours of duty, with their training missions, voices and cutscenes.
**Reimagined** tells them anew on a larger scale, with new missions and new voices, and has 9
tours so far. Together they have over 150 missions. The site presents the campaigns,
the ships and the team.

### Embers of the Empire

**➜ [Embers of the Empire on ModDB](https://www.moddb.com/mods/embers-of-the-empire)**

A new, original Imperial campaign, released in 2026 and set in the *Legends* timeline. It is built on
the 2020 version of XWAU. Its ModDB page has the story, the news and a place to tell the
team what you think.

## Built around OpenXWA

**[OpenXWA](https://github.com/elyosh/OpenXWA) is what makes this possible.** It is an
open-source reimplementation of the game that runs on Linux. It runs the game, and
its importer turns XWAU and TFTC into something that it can play. This tool only gets everything
to that point. If you enjoy the result, the credit belongs to OpenXWA and to the teams that make
the mods. Its page links to its community.

The parts come from separate projects. This tool is the rigging that joins them:

| Part | What it brings |
|-|-|
| *X-Wing Alliance*, your GOG installer | the original game |
| [The mods](#the-mods-and-the-people-who-make-them) | new ships, cockpits, effects and missions |
| [OpenXWA](https://github.com/elyosh/OpenXWA) | the game engine: runs it all on Linux, and imports the mods |
| `innoextract` | opens the GOG installer |

It is a fan project. It isn't made or endorsed by Lucasfilm, Disney, GOG or the projects
above, and it contains none of their files. It gets the mods from their own servers.

**Status:** an early version. XWAU 2025 has been installed from the real
packages, imported into OpenXWA and played. See
[What is tested](#what-is-tested).

## What you need

- Linux on a 64-bit PC (x86-64), with a graphics card that supports Vulkan
- Python 3.11 or newer
- `innoextract`, to open the GOG installer. Most distributions have it as a package. On
  systems like Bazzite or Aurora, use `brew install innoextract`
- your GOG installer, `setup_….exe`, and any `.bin` files that came with it
- disk space for the packages and for each installed folder. On btrfs or XFS
  with reflinks, copies of the game take almost no space

## Getting it

On the GitHub page of this project, choose **Code**, then **Download ZIP**, and unpack it. Or
copy the address there, and use `git clone`. There is nothing to build or install.

## Running it

In a terminal, go to the folder that you unpacked, and start it:

```sh
cd xwa-drydock-main     # or xwa-drydock, after git clone
./xwa-drydock
```

This opens a menu, where you choose by number:

```text
   1  Extract X-Wing Alliance from the GOG installer
   2  Get OpenXWA
   3  Download and install an XWAU-related mod
   4  Import a mod into OpenXWA
   5  Play
   6  Remove mods, imports, the game, OpenXWA or downloads
   7  Folders: see and choose where things go
   8  Check this computer
   0  Exit
```

`0` goes back from every other menu, and `q` quits from anywhere.

For a first installation, go through 1 to 5. The line at the top shows the folder
that everything goes to; 7 changes it. The menu shows each command that it runs, and
everything in it can also be done with commands, as described below.

You can also install it as a command, with one of these:

```sh
uv tool install .
pipx install .
```

The examples below use `xwa-drydock`. From the project folder, type
`./xwa-drydock` instead.

## First steps

These commands change nothing:

```sh
xwa-drydock list       # every mod: version, type, what it needs, size, hash
xwa-drydock doctor     # innoextract, disk space, folders, the mod list
```

Unpack the game. The installer stays as it is:

```sh
xwa-drydock extract ~/Downloads/setup_star_wars_x-wing_alliance.exe
```

If you already have an unmodified copy of the game, use that instead. It is
only read:

```sh
xwa-drydock use ~/Games/XWA
```

Look at what an installation would do, and then do it:

```sh
xwa-drydock install TFTC-R --dry-run
xwa-drydock install TFTC-R
```

`--dry-run` is the preview in the menu. It shows where each file is downloaded to, where each mod is installed,
and which folders you have afterwards. A full mod, such as TFTC-R, gets its own folder, and the mod that it
needs stays as it is. When the packages are downloaded, it also checks every file and script command in them.

`install` finds everything that the mod needs, shows the steps, and asks before
it downloads and again before it installs. In between, you can read the license and the
readme of the mod, and agree or decline. Then it shows what you can decide, such as the
aspect ratio, and you change that by number. `a` shows all components.

To look at a package's components first, download it on its own:

```sh
xwa-drydock download XWAU2025@1.0.0
xwa-drydock components XWAU2025@1.0.0
```

To read the license or the readme of a downloaded package:

```sh
xwa-drydock read XWAU2025@1.0.0
xwa-drydock read XWAU2025@1.0.0 readme
```

A mod is named by its ModId from `list`. `XWAU2025` means its newest version,
and `XWAU2025@1.0.0` a certain one.

## Playing it in OpenXWA

OpenXWA doesn't run an XWAU or TFTC folder directly. It imports the folder and
makes its own mod from it, without changing the folder.

```sh
xwa-drydock openxwa install                     # the regular release
xwa-drydock openxwa import TFTC-R
xwa-drydock play tftc-r-1.4.0                   # the name that the import shows
```

`play` without a name starts OpenXWA with the mod that is chosen in its own options. If you have several builds
of OpenXWA, it starts the one that you played last. In the menu, that one is number 1, where Enter is
enough, and the others follow. `play --build 0.1.0` starts that one. To switch mods, use the **Mods** tab of
**OpenXWA Options** in the game, or name one for `play`.

The regular release is steadier. The development build has the newest features, and may have new bugs:

```sh
xwa-drydock openxwa install --channel development
```

You can have both. Imports use the last one installed that has an importer.

The import needs a graphics card with Vulkan, and can take a long time.

You can also import in the game: start OpenXWA, open **OpenXWA Options** in the
options datapad, go to the **Mods** tab, and choose the installed folder, such
as `~/Games/xwing-alliance/TFTC-R`. Leave the mods folder on that tab as it is: it
is where the imported mod goes, and shouldn't be the installed folder.

The import shows its steps, which one it is doing, and how long each took. An import
can be slow and large. XWAU 2025 1.1.0 took 50 to 80 minutes on integrated graphics,
and 9 to 11 GiB. It also works over SSH, without a display. If it stops, import
again: it uses what is done already. If the connection may break, run it in `tmux` or
`screen`.

At its first start, OpenXWA asks for the original game. Choose the `vanilla`
folder, or the one that you gave to `use`.

OpenXWA updates itself, but the importer that this tool installed doesn't change with it. After an update, run
the same `xwa-drydock openxwa install` command again before you import. Each build gets its own
folder in `OpenXWA`; you can delete old ones.

## Where things are

Everything is in one main folder. It is `~/Games/xwing-alliance`, unless you choose
another one:

| Folder | What it is |
|-|-|
| `vanilla` | the unmodified game, from `extract` |
| `XWAU2025`, `TFTC-R`, … | one folder for each full mod |
| `downloads` | the packages. You can delete them after an installation |
| `OpenXWA` | OpenXWA and its tools |
| `pilots` | the pilots of mods that you removed |

A full mod gets a new folder, made from a copy of the game or of the mod that it
needs. An update, add-on or patch changes the folder of the mod that it is for.
To keep that folder as it is, add `--name NEW-FOLDER`.

### Choosing the main folder

```sh
xwa-drydock root                        # show it
xwa-drydock root /run/media/me/Big/xwa  # use another one from now on
xwa-drydock --root ~/test list          # use another one for this command only
```

- `root` remembers the folder. `--root` goes before the command, wins over the
  remembered folder, and isn't remembered.
- The folder is made when something is put into it.
- **Nothing is moved.** Mods in the old folder stay there, and the tool sees them again
  when you go back to it. To take them along, move the folder yourself, and then choose
  the new place.
- The untouched game is remembered on its own. It can be in the main folder or
  anywhere else. If you move it, choose it again with `xwa-drydock use FOLDER`.
- Mods and the game should be on the same disk. Then copies are fast, and on btrfs or
  XFS take almost no space.
- It can't be your home folder itself, or a folder inside the game or a mod.

### Writing paths

- `~` is your home folder.
- A path that doesn't start with `/` or `~` starts at the folder that you are in. The
  menu shows the full path, and asks before it changes the main folder.
- In commands, put a path with spaces or brackets in quotes, but leave `~/` outside of
  them: `~/"My Games/xwa"`.
- In the menu, quotes aren't needed. Tab completes names, and you can paste a path or
  drop a file on the terminal window.

### Where downloads come from

Two addresses are built in: the mod list on xwaupgrade.com, and the OpenXWA releases on
GitHub. The mod list names the versions, download addresses and hashes, and other lists,
such as the one of TFTC. So new versions show up without an update of this tool.
`catalogue_url` in the settings or `--list-url` uses another mod list.

A package with a SHA-256 hash in the mod list is checked after the download and again
before each installation. The tool says whether the checksum matches, doesn't match, or isn't
available. A package that doesn't match isn't used. The hash comes from the mod list, so it
shows damage and wrong files, but not a mod list that was tampered with. OpenXWA is
checked with the hash that GitHub gives.

### Other files

Each installed folder has a log, `xwa-drydock.log`, with the script commands that
ran, and a record, `.xwa-drydock.json`, of what is installed.

The settings are in `~/.config/xwa-drydock/config.json`:

| Key | Meaning |
|-|-|
| `root` | the main folder. `root` and the menu set it |
| `vanilla` | the unmodified game. `extract` and `use` set it |
| `catalogue_url` | the address of the mod list |
| `last_played` | the build of OpenXWA that `play` starts. `play` sets it |

A copy of the mod list is in `~/.cache/xwa-drydock`. The tool makes no shortcuts or
menu entries, and skips the backup of your pilots that some packages put into the
documents folder.

## Removing it

To remove one thing, use 6 in the menu, or:

```sh
xwa-drydock remove XWAU2025
xwa-drydock remove XWAU2025_Full_1.0.0.zip
xwa-drydock remove xwau2025-1.1.0     # an import in OpenXWA
xwa-drydock remove OpenXWA            # or its version, when there are several
xwa-drydock remove vanilla            # the unmodified game
```

It shows what is deleted and asks first. The pilots of a mod are copied to `pilots`,
unless you add `--discard-pilots`. The installed mods don't need the packages, but
without them, installing again means downloading again.

- **An import** can be made again from the installed mod, but that takes long. If it is the one chosen
  in **OpenXWA Options**, choose another one there.
- **OpenXWA** keeps its settings, pilots and imports elsewhere, and they stay.
- **The unmodified game** is needed to play, to import, and to install another full mod. Only the one in the
  main folder can be removed. A folder that you gave to `use` is yours, and is left alone.

To remove everything, delete the main folder, `~/.config/xwa-drydock` and
`~/.cache/xwa-drydock`. `xwa-drydock root` shows the main folder. Your pilots are in
`UserData` in each mod folder, and in `pilots`.

Imported mods are in OpenXWA's mods folder, which is
`~/.local/share/TotallyOpen/OpenXWA/mods` unless you chose another one in the
**Mods** tab. `remove` only looks in the usual one. If you chose a folder inside an installed mod, `remove`
refuses to delete that mod, as the imported one would go with it. OpenXWA doesn't need the installed folder
after the import.

If you installed the command, remove it with `uv tool uninstall xwa-drydock` or
`pipx uninstall xwa-drydock`.

## If something goes wrong

- **An installation fails after the download.** The packages stay in `downloads`. Choose the
  mod again: the menu offers **Install** instead of **Download and install**.
- **An installation stops halfway.** Every folder is built under a hidden name
  and gets its real name when it is complete, so the folders that you had are
  as before. Run the command again. It continues a download where it stopped,
  and deletes unfinished folders.
- **"Checksum doesn't match".** The file is damaged, or isn't the published one. A new
  download is deleted automatically: run the command again. A file that was in `downloads`
  before isn't deleted, as it can be yours.
- **"Checksum not available".** The mod list has no hash for that package, so the
  tool can only check that the download is complete. The TFTC packages are like that.
- **"Unknown command" or "can't be installed".** The package has something that
  this tool doesn't know. Nothing was installed. The message names the
  component and the line.
- **You downloaded a package with a browser.** Put it into `downloads` with its
  original name.
- **You want a mod again from scratch.** Add `--reinstall`. For a full mod, the old folder
  stays as `NAME.before-<time>`, because it can have your pilots.

`xwa-drydock verify` looks for missing game files, damaged records and file names
that differ only in case. `--debug`, before the command, shows technical details
of an error.

## In scripts

`list` and `components` have `--json`. `download --yes` asks nothing. `install --yes` asks nothing either, which
means that you agree to the licenses of the packages. It stops if there are warnings about the components;
`--accept-warnings` goes on.
`--with KEY` and `--without KEY` choose components, and `ModId:KEY` means one of
a mod that is needed first. The exit code is 0 when all went well.

## What is tested

The automatic tests and the trial runs use small imitations of the game and of
mod packages: whole installations from the game to a patched second mod, damaged and
hostile packages, broken downloads, and runs that were killed at random moments.

A real GOG installer and the real packages of XWAU 2025 1.0.0 and 1.1.0 were also
installed, on btrfs with reflinks. The installed files were compared with the
packages. Later the whole way was done from the menu over SSH, with a full download: the game,
OpenXWA, XWAU 2025 1.1.0 and what it needs, and the import. The import had no failures. That was with the
development build of OpenXWA. The regular release was tested after that: installing it, importing a mod
with it, and playing. Removing a real mod with `remove` was tested too.

Not tested yet:

- installing the real TFTC or Embers of the Empire packages, and importing the result
- installing the tool with `uv` or `pipx`

If you have a folder that the original installer made, comparing it with one
from this tool is the best test:

```sh
diff -rq XWAU-from-the-original-installer ~/Games/xwing-alliance/XWAU2025
```

## Development

[DESIGN.md](DESIGN.md) describes the modules, the package format and how an
installation is made safe. Run the tests with:

```sh
uv run --with pytest pytest
```

## License

xwa-drydock has the [MIT license](LICENSE). That is only for this tool. The game, the mods and
OpenXWA have their own licenses. You see the license of a mod before it is installed.
