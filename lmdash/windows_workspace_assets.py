"""Opt-in Windows x64 Vulkan engine cache, separate from the CPU starter."""

from dataclasses import replace
from time import monotonic

from . import starter_assets as shared
from .windows_starter_assets import (
    _B12359_COMMON_MEMBERS, _B12359_SERVER_NAMES, _WindowsAssetStore,
    _cpu_zip_metadata, _extract_reviewed_zip,
)

_ARCHIVE = 'llama-b12359-bin-win-vulkan-x64.zip'
VULKAN_ENGINE = replace(
    shared.ENGINE, id='llama-vulkan', filename=_ARCHIVE,
    url=f'https://github.com/ggml-org/llama.cpp/releases/download/b12359/{_ARCHIVE}',
    sha256='e8d18c6e4210cca87e7307c2ea78363ac8d158e4e1397358ec96ab70b53a0d5e', size=38_090_643,
)

# All 53 entries were reviewed. The 52 shared member hashes match the CPU
# archive; only this DLL is new. No RPC plugin, other tools or driver DLLs are
# installed. ggml loads this backend dynamically; it imports vulkan-1.dll.
_VULKAN_DLL = 'ggml-vulkan.dll'
_ZIP_MEMBERS = _B12359_COMMON_MEMBERS | {
    _VULKAN_DLL: (42138624, '9cc0d9416bf032caa58af66fc7fe700e35a476b74cab94fcb45e08f4eca8213c'),
}
_INSTALLED_ZIP_NAMES = _B12359_SERVER_NAMES | {_VULKAN_DLL}


def _vulkan_zip_metadata(entry):
    if entry.orig_filename == _VULKAN_DLL:
        return _cpu_zip_metadata(entry)  # MS-DOS regular file with NTFS timestamps.
    # The rest have Unix regular-file 0644 attributes, a single mtime and
    # the Info-ZIP uid/gid block. Validate but do not apply archive metadata.
    extra = entry.extra
    return (entry.create_system == 3 and entry.external_attr == 0x81A40000
            and len(extra) == 24 and extra[:5] == b'UT\x05\x00\x03'
            and extra[9:] == bytes.fromhex('75780b000104e903000004e9030000'))


class _RejectedVulkanCache(shared.RejectedCachedAsset):
    def __init__(self):
        # The shared job handler preserves this path-free recovery hint.
        RuntimeError.__init__(self, 'The existing Vulkan engine directory failed verification. LMDash left it untouched.')
        self.hint = {'asset_id': VULKAN_ENGINE.id}


class WindowsVulkanAssets(_WindowsAssetStore):
    """Download and guard the pinned workspace engine without executing it."""

    asset = VULKAN_ENGINE
    _unsupported = 'The Vulkan engine requires native Windows x64 on Intel or AMD.'
    _engine_dir = f'llama-{VULKAN_ENGINE.revision}-win-vulkan-x64'

    def __init__(self, data, *, chunks=None):
        super().__init__(data, chunks=chunks)
        self.root = data / 'workspace-assets'

    @classmethod
    def _assets(cls):  # pyright: ignore[reportIncompatibleMethodOverride] - the shared job iterates the tuple.
        return (cls.asset,)

    @staticmethod
    def _rejected_engine():
        return _RejectedVulkanCache()

    @staticmethod
    def _engine_files():
        return {name: _ZIP_MEMBERS[name] for name in sorted(_INSTALLED_ZIP_NAMES)}

    @staticmethod
    def _extract_zip(payload, create_file, budget):
        _extract_reviewed_zip(payload, create_file, budget, _ZIP_MEMBERS, _INSTALLED_ZIP_NAMES, _vulkan_zip_metadata)

    def start(self, ids: list[str]) -> dict:
        if ids != [self.asset.id]:
            raise ValueError('Choose the built-in Vulkan engine asset ID.')
        return super().start(ids)

    def _install(self, root, asset, budget):
        # The generic job gives non-starter-engine IDs the model deadline.
        # Keep the Windows engine deadline for download, verification and publish.
        self._install_engine(root, asset, replace(budget, deadline=min(budget.deadline, monotonic() + 600)))

    def recovery_location(self, asset_id):
        if asset_id != self.asset.id:
            raise ValueError('Choose the built-in Vulkan engine asset ID.')
        try:
            self.verify_engine()
        except _RejectedVulkanCache:
            if str(self.root).isprintable():
                return {'asset_id': asset_id, 'folder': str(self.root), 'name': self._engine_dir}
        except (OSError, ValueError):
            pass
        raise shared._Rejected('No rejected Vulkan engine could be confirmed. Check again before retrying.')
