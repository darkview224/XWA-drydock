import subprocess
import sys

import pytest

from test_cli import Terminal, run  # noqa: F401  (run is a fixture)
from test_menu import use_menu  # noqa: F401  (a fixture)
from test_workflow import world  # noqa: F401  (a fixture)
from xwa_drydock import websites
from xwa_drydock.ui import Reporter

LAUNCH = websites._launch       # before the fixture `opened` replaces it
NEBULA, COMET = "https://nebula.example/", "https://comet.example/"


@pytest.fixture
def teams(world, monkeypatch):  # noqa: F811
    """Two teams: COMET is built on NEBULA, and SPARK is by the NEBULA team, with its own page."""
    details = {"NEBULA": ("Nebula Team", NEBULA), "SPARK": ("Nebula Team", NEBULA + "spark"), "COMET": ("", COMET)}
    for mod in world.mods["list"] + world.mods["pack"]:
        if mod["ModId"] in details:
            mod["Company"], mod["Url"] = details[mod["ModId"]]
    world.publish()
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    return world


def answer(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", Terminal(text))


def test_install_opens_the_websites_or_cancels(teams, run, opened, monkeypatch):  # noqa: F811
    answer(monkeypatch, "y\n0\n")
    code, _, err = run("install", "COMET")
    assert code == 1 and opened == [] and not teams.root.exists()
    assert "Nothing was downloaded" in err and "isn't one of the choices" in err
    answer(monkeypatch, "1\n" + "\n" * 3 + "y\n")
    code, out, err = run("install", "COMET")
    assert code == 0, err
    assert opened == [COMET, NEBULA]
    assert err.index("PLEASE VISIT") < err.index("Open the websites, and download") < err.index("Downloading ")
    assert "by Nebula Team" in err and err.count(NEBULA) == err.count(COMET) == 2
    assert NEBULA not in out


def test_only_the_teams_of_this_installation(teams, run, opened, monkeypatch):  # noqa: F811
    run("install", "NEBULA", "--yes")
    assert opened == []
    answer(monkeypatch, "1\n\ny\n")
    code, _, err = run("install", "COMET")
    assert code == 0 and opened == [COMET] and COMET in err and NEBULA not in err
    answer(monkeypatch, "\ny\n")
    assert run("install", "COMET", "--reinstall")[0] == 0 and opened == [COMET]


def test_a_website_opens_once_in_a_run(teams, run, opened, monkeypatch):  # noqa: F811
    answer(monkeypatch, "y\n")
    websites.visit([websites.Site("", "", NEBULA)], Reporter(quiet=True))
    code, _, err = run("download", "NEBULA@1.0")
    assert code == 0 and opened == [NEBULA] and "[y/N]" in err


def test_one_site_for_each_team(teams, run, opened, monkeypatch):  # noqa: F811
    answer(monkeypatch, "1\n")
    code, _, err = run("download", "SPARK", "--with-prerequisites")
    assert code == 0 and opened == [NEBULA] and "nebula.example/spark" not in err


@pytest.mark.parametrize("case", ["ssh", "no display", "no terminal", "--yes", "--dry-run"])
def test_when_no_browser_opens(teams, run, opened, monkeypatch, case):  # noqa: F811
    answer(monkeypatch, "1\n\n\ny\n")
    if case == "ssh":
        monkeypatch.setenv("SSH_CONNECTION", "192.0.2.1 1 192.0.2.2 22")
    elif case == "no display":
        monkeypatch.delenv("DISPLAY")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    options = [case] if case.startswith("--") else []
    if case == "no terminal":
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
        code, _, err = run("download", "NEBULA")
    else:
        code, _, err = run("install", "NEBULA", *options)
    assert code == 0, err
    assert opened == [] and "in your browser" not in err
    assert (NEBULA in err) == (case != "--dry-run")
    assert ("Show the address to visit, and download" in err) == (case in ("ssh", "no display"))


def test_a_browser_that_fails_stops_nothing(teams, run, monkeypatch):  # noqa: F811
    def broken(*_, **__):
        raise OSError("no")
    monkeypatch.setattr(websites, "_launch", LAUNCH)
    monkeypatch.setattr(websites.shutil, "which", lambda _: "/bin/xdg-open")
    monkeypatch.setattr(subprocess, "Popen", broken)
    answer(monkeypatch, "1\n\n\ny\n")
    code, _, err = run("install", "NEBULA")
    assert code == 0 and "No browser can be opened" in err
    monkeypatch.setattr(websites.shutil, "which", lambda _: None)
    assert LAUNCH(NEBULA) is False


def test_launch_starts_the_default_browser(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(websites.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: calls.append((command, options)))
    assert LAUNCH(NEBULA)
    assert calls[0][0] == ["/bin/xdg-open", NEBULA] and calls[0][1]["start_new_session"]


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "--help", "https://a.example/ b"])
def test_only_web_addresses(teams, run, opened, monkeypatch, url):  # noqa: F811
    teams.mods["list"][0]["Url"] = url
    teams.publish()
    answer(monkeypatch, "y\n")
    code, _, err = run("download", "NEBULA@1.0")
    assert code == 0 and opened == [] and ">>>" not in err
    assert "Warning:" in err and "is not an http or https address" in err


def test_a_list_cannot_open_many_tabs(opened, monkeypatch):
    monkeypatch.setattr(websites, "can_open", lambda: True)
    sites = [websites.Site(str(number), "", f"https://{number}.example") for number in range(20)]
    websites.visit(sites, Reporter(quiet=True))
    assert len(opened) == websites.MOST_TABS


def test_the_menu_of_a_mod(teams, use_menu, opened):  # noqa: F811
    """After the website and the preview, the same menu is there, and the website isn't opened again."""
    code, out, err = use_menu("3", "1", "1", "2", "3", "y", "", "y", "0", "q")
    assert code == 0 and opened == [NEBULA], err
    assert out.count(f"1  Visit the website: {NEBULA}") == 3 and "This was a preview" in out
    assert teams.layers("NEBULA") == ["NEBULA 1.0"]


def test_the_menu_of_openxwa(use_menu, opened, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    assert use_menu("2", "1", "0", "0")[1].count("Development build") == 2
    assert opened == [websites.OPENXWA.url]
