import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from urllib3.exceptions import HTTPError, MaxRetryError, NewConnectionError

# Optional callbacks for callers that need to prepare for a dialog.
dialog_callbacks = []


# also used by: continuous.py, notebook/fast_build.py, flowchart/watch_graph.py
def start_browser():
    """Prefer Chrome/Chromium, using installed drivers before discovery.

    If only GeckoDriver is installed, use Firefox directly. Otherwise try
    Chrome first, including version-mismatch recovery, then Firefox.
    """
    from selenium import webdriver
    from selenium.common.exceptions import (
        SessionNotCreatedException,
        WebDriverException,
    )
    from selenium.webdriver.chrome.service import Service as ChromeService
    from selenium.webdriver.firefox.service import Service as FirefoxService

    chrome_driver = shutil.which("chromedriver")
    firefox_driver = shutil.which("geckodriver")
    chrome_error = None
    if chrome_driver or not firefox_driver:
        browser_path = (
            shutil.which("google-chrome")
            or shutil.which("google-chrome-stable")
            or shutil.which("chromium")
            or shutil.which("chromium-browser")
        )
        # {{{ Try the local cache before allowing online driver discovery.
        # Selenium Manager can reconcile the installed browser with its cache
        # offline. If the cached driver is stale, use ordinary discovery.
        if not chrome_driver and browser_path:
            from selenium.webdriver.common.selenium_manager import (
                SeleniumManager,
            )

            try:
                driver = SeleniumManager().binary_paths([
                    "--browser", "chrome", "--browser-path", browser_path,
                    "--offline", "--avoid-stats",
                ]).get("driver_path")
                if driver and os.path.isfile(driver):
                    options = webdriver.ChromeOptions()
                    options.binary_location = browser_path
                    return webdriver.Chrome(
                        service=ChromeService(driver), options=options,
                    )
            except WebDriverException:
                pass
        # }}}
        # {{{ Use installed ChromeDriver without an online Manager lookup
        kwargs = {}
        if chrome_driver:
            options = webdriver.ChromeOptions()
            # Debian's driver defaults to Chromium even if Chrome is installed;
            # retain Selenium Manager's preference for Google Chrome.
            if browser_path:
                options.binary_location = browser_path
            kwargs = {
                "service": ChromeService(chrome_driver),
                "options": options,
            }
        # }}}
        try:
            try:
                return webdriver.Chrome(**kwargs)
            except SessionNotCreatedException as exc:
                # {{{ Retry ChromeDriver's explicit browser-version rejection
                details = str(exc)
                driver_match = re.search(
                    r"ChromeDriver only supports Chrome version (\d+)", details
                )
                browser_match = re.search(
                    r"Current browser version is (\d+)", details
                )
                if driver_match is None or browser_match is None:
                    raise
                print(
                    "pydifft: warning: ChromeDriver "
                    f"{driver_match.group(1)} and Chrome "
                    f"{browser_match.group(1)} do not match; retrying "
                    "with the driver version check disabled.",
                    file=sys.stderr,
                )
                service = kwargs.get("service")
                kwargs["service"] = ChromeService(
                    executable_path=service.path if service else None,
                    service_args=[
                        *(service.service_args if service else []),
                        "--disable-build-check",
                    ],
                )
                return webdriver.Chrome(**kwargs)
                # }}}
        except WebDriverException as exc:
            chrome_error = exc
            print(
                f"pydifft: warning: Chrome/Chromium could not start: {exc}\n"
                "Trying Firefox instead.",
                file=sys.stderr,
            )

    try:
        if firefox_driver:
            return webdriver.Firefox(service=FirefoxService(firefox_driver))
        return webdriver.Firefox()
    except WebDriverException as exc:
        if chrome_error is not None:
            raise exc from chrome_error
        raise


def prepare_for_dialog():
    """Notify registered callers before a dialog appears."""
    for callback in list(dialog_callbacks):
        callback()


# also used by: continuous.py
def browser_driver_disconnected(error):
    """Recognize Selenium transport errors from an unreachable driver."""
    if isinstance(error, MaxRetryError):
        error = error.reason
    return isinstance(error, NewConnectionError)


# also used by: continuous.py, notebook/fast_build.py, flowchart/watch_graph.py
def browser_window_is_alive(browser):
    # Keep all browser liveness checks in one place so watch commands share
    # the same shutdown behavior when a user closes the browser window.
    # Do not probe with execute_script here: page navigations can briefly
    # interrupt script execution even while the window is still open.
    from selenium.common.exceptions import (
        InvalidSessionIdException, NoSuchWindowException, WebDriverException,
    )

    if browser is None:
        return False
    try:
        handles = browser.window_handles
        if not handles:
            return False
        return True
    except (InvalidSessionIdException, NoSuchWindowException):
        return False
    except HTTPError as error:
        if browser_driver_disconnected(error):
            return False
        raise
    except WebDriverException:
        # A transient command failure is not evidence of a closed window.
        return True


# also used by: continuous.py, notebook/fast_build.py, flowchart/watch_graph.py
def close_browser_window(browser):
    # Close a Selenium browser session and ignore errors from already-closed
    # windows so cleanup paths stay simple.
    if browser is None:
        return
    try:
        browser.quit()
    except Exception:
        pass


# also used by: notebook/fast_build.py (qmdb's forward search), besides
# cpb in continuous.py; tests/test_continuous_shutdown.py monkeypatches it
def forward_search_in_browser(browser, search_text):
    if browser is None or not search_text:
        return False
    try:
        request = json.loads(search_text)
        source, line = request["source"], request["line"]
    except (ValueError, TypeError, KeyError):
        return False
    if not isinstance(source, str) or type(line) is not int or line < 1:
        return False
    found = browser.execute_script(
        "return Boolean(window.pydifftForwardLine?.(...arguments));",
        source, line,
    )
    if not found:
        print(f"No mapped preview location for {source}:{line}")
    # Bring the browser window to the foreground on Linux, but only when it
    # found the text, since every qmdb session hears it.
    if not found or not sys.platform.startswith("linux"):
        return found
    window_title = browser.execute_script("return document.title;")
    if not window_title:
        return found
    wayland = (
        os.environ.get("XDG_SESSION_TYPE") == "wayland"
        or bool(os.environ.get("WAYLAND_DISPLAY"))
    )
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    if wayland and "KDE" in desktop:
        # {{{ ask KWin to activate the window through a one-shot KWin script
        # Native Wayland windows are invisible to wmctrl, and Wayland does
        # not let a background process raise a window itself, but KWin
        # scripts may set the active window.  The browser's window caption
        # is the page title plus a browser suffix such as " - Google Chrome".
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            print("Cannot reach the D-Bus session bus to focus the preview.")
            return found
        script_name = f"pydifft_focus_{os.getpid()}"
        scripting = QDBusInterface(
            "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus
        )
        with tempfile.NamedTemporaryFile(
            "w", suffix=".js", delete=False
        ) as script_file:
            script_file.write(
                f"const title = {json.dumps(window_title)};\n"
                "for (const w of workspace.windowList()) {\n"
                "    if (w.normalWindow && w.caption.startsWith(title)) {\n"
                "        workspace.activeWindow = w;\n"
                "        break;\n"
                "    }\n"
                "}\n"
            )
        try:
            scripting.call("unloadScript", script_name)
            reply = scripting.call("loadScript", script_file.name, script_name)
            if reply.errorMessage() or not reply.arguments():
                print("KWin refused the focus script:", reply.errorMessage())
                return found
            QDBusInterface(
                "org.kde.KWin",
                f"/Scripting/Script{reply.arguments()[0]}",
                "org.kde.kwin.Script",
                bus,
            ).call("run")
            scripting.call("unloadScript", script_name)
        finally:
            os.unlink(script_file.name)
        # }}}
    elif wayland:
        print(
            "Raising the preview window is only implemented for X11 (wmctrl)"
            " and KDE Wayland; XDG_CURRENT_DESKTOP="
            + os.environ.get("XDG_CURRENT_DESKTOP", "")
        )
    elif os.environ.get("DISPLAY") and shutil.which("wmctrl"):
        # wmctrl -a matches a case-insensitive substring of the window
        # title, so the bare page title also matches browser suffixes.
        subprocess.run(["wmctrl", "-a", window_title], check=False)
    return found
