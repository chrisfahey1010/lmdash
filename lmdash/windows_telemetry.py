"""Physical RAM and adapter-wide dedicated memory, never a process budget."""

import ctypes as C
import re
from uuid import UUID


class _Memory(C.Structure):
    _fields_ = [('length', C.c_uint32), ('load', C.c_uint32), ('total', C.c_uint64),
                ('available', C.c_uint64), ('unused', C.c_uint64 * 5)]


def _physical():
    memory = _Memory()
    memory.length = C.sizeof(memory)
    if not C.WinDLL('kernel32', winmode=0x800).GlobalMemoryStatusEx(C.byref(memory)):
        raise OSError('Physical memory unavailable')
    return memory.total, memory.available


def ram_info(read=_physical):
    try:
        total, available = read()
        if type(total) is int and type(available) is int and total > 0 and 0 <= available <= total:
            return dict(total_bytes=total, available_bytes=available, used_bytes=total - available)
    except (AttributeError, OSError):
        pass
    return None


class _Description(C.Structure):
    # DXGI_ADAPTER_DESC1
    _fields_ = [('name', C.c_wchar * 128), ('ids', C.c_uint32 * 4), ('dedicated', C.c_size_t),
                ('system', C.c_size_t), ('shared', C.c_size_t), ('low', C.c_uint32),
                ('high', C.c_uint32), ('flags', C.c_uint32)]


def _method(obj, index, *types):
    table = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
    return C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])


def _adapters():
    dxgi = C.WinDLL('dxgi.dll', winmode=0x800)
    iid = C.create_string_buffer(UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le)
    factory = C.c_void_p()
    if dxgi.CreateDXGIFactory1(iid, C.byref(factory)):
        raise OSError('DXGI unavailable')
    result = []
    try:
        enum = _method(factory, 12, C.c_uint, C.POINTER(C.c_void_p))  # IDXGIFactory1::EnumAdapters1
        for index in range(64):
            adapter = C.c_void_p()
            hr = enum(factory, index, C.byref(adapter)) & 0xffffffff
            if hr == 0x887a0002:  # DXGI_ERROR_NOT_FOUND
                return result
            if hr:
                break
            try:
                desc = _Description()
                if _method(adapter, 10, C.POINTER(_Description))(adapter, C.byref(desc)):  # GetDesc1
                    break
                if not desc.flags & 3:  # exclude remote and software adapters
                    result.append(((desc.high, desc.low), desc.name, desc.dedicated, desc.shared))
            finally:
                _method(adapter, 2)(adapter)  # IUnknown::Release
    finally:
        _method(factory, 2)(factory)
    raise OSError('Incomplete adapter enumeration')


class _Value(C.Structure):
    _fields_ = [('name', C.c_wchar_p), ('status', C.c_uint32), ('value', C.c_int64)]


def _sample():
    adapters = _adapters()
    pdh = C.WinDLL('pdh.dll', winmode=0x800)
    query, counter = C.c_void_p(), C.c_void_p()
    if pdh.PdhOpenQueryW(None, 0, C.byref(query)):
        raise OSError('Performance counters unavailable')
    try:
        path = r'\GPU Adapter Memory(*)\Dedicated Usage'
        if pdh.PdhAddEnglishCounterW(query, path, 0, C.byref(counter)) or pdh.PdhCollectQueryData(query):
            raise OSError('No GPU counters')
        size, count = C.c_uint32(65536), C.c_uint32()
        items = C.create_string_buffer(size.value)
        if (pdh.PdhGetFormattedCounterArrayW(counter, 0x400, C.byref(size), C.byref(count), items)
                or count.value > C.sizeof(items) // C.sizeof(_Value)):
            raise OSError('Incomplete GPU counters')
        rows = []
        for item in C.cast(items, C.POINTER(_Value))[:count.value]:
            match = re.fullmatch(r'luid_(0x[0-9a-f]+)_(0x[0-9a-f]+)_phys_\d+', item.name or '', re.I)
            if match and item.status in (0, 1):
                rows.append((tuple(int(v, 16) for v in match.groups()), item.value))
        return adapters, rows
    finally:
        pdh.PdhCloseQuery(query)


def gpu_info(device=None, read=_sample):
    try:
        adapters, usage = read()
        [(luid, name, total, shared)] = [a for a in adapters if device is None or a[1] == device]
        [used] = [value for key, value in usage if key == luid]
        if total > 0 and 0 <= used <= total:
            return dict(name=name, total_bytes=total, used_bytes=used,
                        shared_capacity_bytes=shared, kind='dedicated')
    except (AttributeError, OSError, ValueError):
        pass
    return None
