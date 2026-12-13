from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import sublime
from LSP.plugin import ClientConfig
from LSP.plugin import LspPlugin
from LSP.plugin import OnPreStartContext
from LSP.plugin import PluginStartError
from lsp_utils import InstallDirectory
from lsp_utils import PlatformAssets
from lsp_utils import download_and_extract_github_asset
from lsp_utils import select_platform_asset

VERSION = "1.18.0"
"""
Update this single git tag to download a newer version.
After changing this tag, go through the server settings again to see
if any new server settings are added or old ones removed.
"""
SETTINGS_FILENAME = "LSP-nimlangserver.sublime-settings"
REPOSITORY = "nim-lang/langserver"
ASSETS: PlatformAssets = {
    "linux-arm64": "nimlangserver-linux-arm64.tar.gz",
    "linux-x64": "nimlangserver-linux-amd64.tar.gz",
    "osx-arm64": "nimlangserver-macos-arm64.zip",
    "osx-x64": "nimlangserver-macos-amd64.zip",
    # There's no Windows ARM64 build. The x64 one runs emulated.
    "windows-arm64": "nimlangserver-windows-amd64.zip",
    "windows-x64": "nimlangserver-windows-amd64.zip",
}
BINARY = "nimlangserver.exe" if sublime.platform() == "windows" else "nimlangserver"


def set_setting_and_save(key: str, value: str) -> None:
    settings = sublime.load_settings(SETTINGS_FILENAME)
    settings.set(key, value)
    return sublime.save_settings(SETTINGS_FILENAME)


def project_lsp_settings(window: sublime.Window | None, config_name: str) -> tuple[dict, dict] | None:
    """Returns the project data and the config overrides within it, if the project defines any."""
    project_data = window.project_data() if window else None
    if not isinstance(project_data, dict):
        return None
    settings = project_data.get("settings")
    lsp_settings = settings.get("LSP") if isinstance(settings, dict) else None
    overrides = lsp_settings.get(config_name) if isinstance(lsp_settings, dict) else None
    return (project_data, overrides) if isinstance(overrides, dict) else None


def get_project_lsp_setting(window: sublime.Window | None, config_name: str, key: str) -> bool:
    project_settings = project_lsp_settings(window, config_name)
    return project_settings is not None and key in project_settings[1]


def set_project_lsp_setting_and_save(window: sublime.Window, config_name: str, key: str, value: str) -> None:
    project_settings = project_lsp_settings(window, config_name)
    if project_settings is None:
        return
    project_data, overrides = project_settings
    overrides[key] = value
    window.set_project_data(project_data)


def download_server(path: Path) -> None:
    asset = select_platform_asset(ASSETS)
    download_and_extract_github_asset(REPOSITORY, f"v{VERSION}", asset, path, executables=[BINARY])


class NimlangserverPlugin(LspPlugin):
    @classmethod
    def on_pre_start_async(cls, context: OnPreStartContext) -> None:
        configuration = context.configuration
        if cls.needs_update_or_installation(configuration):
            cls.install_or_update(configuration, context.view.window())
        cls.remove_legacy_installation()
        binary_setting = cls.binary_setting(configuration)
        if binary_setting:
            path = cls.system_server_path(binary_setting)
            if path and cls.get_server_version(path) < (1, 2, 0):
                raise PluginStartError("The minimum required nimlangserver version (1.2.0) is not satisfied.")
        path = shutil.which("nim")
        if path is None or not os.path.isfile(path):
            raise PluginStartError("Nim is not in PATH.")
        server_path = cls.server_path(configuration)
        if not server_path:
            raise PluginStartError("nimlangserver is currently not installed.")
        configuration.command = [server_path]

    @classmethod
    def binary_setting(cls, configuration: ClientConfig) -> str:
        """The "binary" setting: the nimlangserver to use, or empty to download it."""
        binary = configuration.root_settings.get("binary")
        return binary if isinstance(binary, str) else ""

    @classmethod
    def get_server_version(cls, path: str) -> tuple[int, int, int]:
        with subprocess.Popen([path, "-v"], stdout=subprocess.PIPE, shell=os.name == "nt") as process:
            stdout, _ = process.communicate(timeout=5)

            if process.returncode == 0:
                v = [int(s) for s in stdout.split(b".")]
                return (v[0], v[1], v[2])
            else:
                return (0, 0, 0)

    @classmethod
    def managed_install_dir(cls) -> InstallDirectory:
        return InstallDirectory(cls.plugin_storage_path, "server", VERSION)

    @classmethod
    def managed_server_path(cls) -> str | None:
        install_dir = cls.managed_install_dir()
        if not install_dir.is_installed():
            return None
        # Installed already, so this only records that the installation is in use.
        return str(install_dir.install(download_server) / BINARY)

    @classmethod
    def remove_legacy_installation(cls) -> None:
        """Remove the server that previous releases extracted directly into the package storage."""
        try:
            (cls.plugin_storage_path / BINARY).unlink()
        except OSError:
            pass  # Already removed, or still in use (on Windows) and retried on the next start.

    @classmethod
    def system_server_path(cls, binary: str) -> str | None:
        binary_path = shutil.which(binary) or binary
        if not os.path.isfile(binary_path):
            return None
        return binary_path

    @classmethod
    def server_path(cls, configuration: ClientConfig) -> str | None:
        """The command to start the server."""
        binary_setting = cls.binary_setting(configuration)
        if binary_setting:
            return cls.system_server_path(binary_setting)
        else:
            return cls.managed_server_path()

    @classmethod
    def needs_update_or_installation(cls, configuration: ClientConfig) -> bool:
        binary_setting = cls.binary_setting(configuration)
        if not binary_setting:
            # The managed server is installed into a directory per version.
            return not cls.managed_install_dir().is_installed()
        path = cls.system_server_path(binary_setting)
        version_tuple = tuple(int(n) for n in VERSION.split('.'))
        return not path or cls.get_server_version(path) < version_tuple

    @classmethod
    def install_or_update(cls, configuration: ClientConfig, window: sublime.Window | None) -> None:
        binary_setting = cls.binary_setting(configuration)
        if binary_setting:
            if cls.system_server_path(binary_setting):
                msg = "A newer version of nimlangserver is available."
            else:
                msg = "nimlangserver was not found in your PATH."
            in_project = get_project_lsp_setting(window, configuration.name, "binary")
            settings_location = "project settings" if in_project else f"{cls.name} settings"
            answer = sublime.ok_cancel_dialog(
                f"{msg} Would you like to auto-install nimlangserver from GitHub?\n\n"
                f"The \"binary\" setting will be changed to \"\" in the {settings_location}.",
                ok_title="Install")
            if not answer:
                # Keep using the configured nimlangserver, if there is one.
                return
            if window and in_project:
                set_project_lsp_setting_and_save(window, configuration.name, "binary", "")
            else:
                set_setting_and_save("binary", "")
            # Use the downloaded server for this start already.
            configuration.root_settings["binary"] = ""
        cls.managed_install_dir().install(download_server)


def plugin_loaded() -> None:
    NimlangserverPlugin.register()


def plugin_unloaded() -> None:
    NimlangserverPlugin.unregister()
