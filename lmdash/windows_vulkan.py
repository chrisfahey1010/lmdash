"""Device and startup evidence from the pinned b12359 llama.cpp Vulkan build."""
from collections import Counter
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class VulkanDevice:
    token: str
    name: str
    total_mib: int


# b12359 excludes CPU Vulkan devices during backend enumeration. Also reject
# unknown or emulated implementations rather than inferring hardware from a
# Vulkan ordinal. Keep free memory out of identities; it varies during Switch.
_HARDWARE = re.compile(r'\b(?:AMD|ATI|Radeon|NVIDIA|GeForce|Quadro|Intel|Adreno|Qualcomm)\b', re.I)
_SOFTWARE = re.compile(r'llvmpipe|softpipe|swiftshader|software|basic render|warp|dozen|d3d12|\bCPU\b', re.I)
_DEVICE_ROW = re.compile(r'\s+(Vulkan[0-9]{1,3}): ([^\r\n]{1,180}) \(([0-9]{1,8}) MiB, [0-9]{1,8} MiB free\)')


def parse_devices(output: str) -> tuple[VulkanDevice, ...]:
    lines = output.splitlines()
    headings = [i for i, line in enumerate(lines) if line.strip() == 'Available devices:']
    if len(headings) != 1:
        raise ValueError('llama.cpp did not return a recognizable Vulkan device list.')
    devices = []
    tokens = set()
    for line in lines[headings[0] + 1:]:
        match = _DEVICE_ROW.fullmatch(line)
        if not match:
            if re.match(r'\s+Vulkan', line):
                raise ValueError('llama.cpp returned an unrecognized Vulkan device record.')
            continue
        token, name, total = match.groups()
        if token in tokens:
            raise ValueError('llama.cpp returned duplicate Vulkan device records.')
        tokens.add(token)
        if name.isprintable() and not _SOFTWARE.search(name) and _HARDWARE.search(name) and int(total) > 0:
            devices.append(VulkanDevice(token, name, int(total)))
    indistinguishable = Counter((item.name, item.total_mib) for item in devices)
    if any(count > 1 for count in indistinguishable.values()):
        raise ValueError('Identical Vulkan adapters could not be distinguished safely by this engine.')
    return tuple(devices)


_USING = re.compile(r'llama_prepare_model_devices: using device (\S+) \((.{1,180})\) \(([^\r\n]{1,48})\) - [0-9]+ MiB free')
_LAYERS = re.compile(r'load_tensors: offloaded ([0-9]{1,6})/([0-9]{1,6}) layers to GPU')
_BUFFER = re.compile(r'load_tensors: +(?P<backend>Vulkan[0-9]{1,3}) model buffer size = +(?P<mib>[0-9]{1,8}\.[0-9]{2}) MiB')
_FATAL = re.compile(r'(?:(?:ggml_vulkan|Vulkan).*?(?:device lost|device fault)|VK_ERROR_|ErrorOutOf(?:Device|Host)Memory|failed to (?:load model|allocate (?:model|Vulkan|device|compute)))', re.I)


@dataclass(frozen=True)
class Placement:
    state: str
    placed: int | None = None
    total: int | None = None


def hardware_offload(lines: list[str], device: VulkanDevice, requested: str = 'all') -> Placement:
    """Inspect startup-only output. Never infer offload from a health reply."""
    used = []
    layer_counts = []
    buffers = []
    for line in lines:
        if line.startswith('Vulkan startup error: ') or _FATAL.search(line):
            return Placement('invalid')
        line = line.strip()
        if match := _USING.fullmatch(line):
            token, name, _device_id = match.groups()
            used.append((token, name))
        elif match := _LAYERS.fullmatch(line):
            placed, total = map(int, match.groups())
            layer_counts.append((placed, total))
        elif match := _BUFFER.fullmatch(line):
            buffers.append(match['backend'] == device.token and float(match['mib']) > 0)
    if (any(pair != (device.token, device.name) for pair in used)
            or len(set(layer_counts)) > 1 or not all(buffers)):
        return Placement('invalid')
    if not layer_counts:
        return Placement('pending')
    placed, total = layer_counts[0]
    if not 0 < placed <= total or (placed != total if requested == 'all' else str(placed) != requested):
        return Placement('invalid', placed, total)
    return Placement('verified' if used and buffers else 'pending', placed, total)


GPU_FAILURE = ('Vulkan placement could not be verified. Try fewer layers, a smaller GGUF, reduce context, '
               'check your Vulkan graphics driver, or explicitly choose CPU.')
