"""Read physical adapter identity without loading an inference model."""

import ctypes
import json
import os
from uuid import UUID


_PTR = ctypes.c_void_p
_UINT = ctypes.c_uint32
_UUID_BYTES = ctypes.c_ubyte * 16
DISABLE_VULKAN_LAYERS = "VK_LAYER_AMD_switchable_graphics,VK_LAYER_OW_*"


class ApplicationInfo(ctypes.Structure):
    _fields_ = [("kind", _UINT), ("next", _PTR), ("application", ctypes.c_char_p), ("version", _UINT),
                ("engine", ctypes.c_char_p), ("engine_version", _UINT), ("api_version", _UINT)]


class InstanceInfo(ctypes.Structure):
    _fields_ = [("kind", _UINT), ("next", _PTR), ("flags", _UINT), ("application", ctypes.POINTER(ApplicationInfo)),
                ("layer_count", _UINT), ("layers", _PTR), ("extension_count", _UINT), ("extensions", _PTR)]


class DeviceId(ctypes.Structure):
    _fields_ = [("kind", _UINT), ("next", _PTR), ("device", _UUID_BYTES), ("driver", _UUID_BYTES),
                ("luid", ctypes.c_ubyte * 8), ("node", _UINT), ("luid_valid", _UINT)]


class DeviceProperties(ctypes.Structure):
    # The loader writes VkPhysicalDeviceProperties into the aligned buffer.
    _fields_ = [("kind", _UINT), ("next", _PTR), ("properties", ctypes.c_uint64 * 128)]


def vulkan_adapters():
    """Return the loader ordinals and UUIDs of its physical GPUs."""
    try:
        library = (ctypes.WinDLL("vulkan-1.dll", winmode=0x800) if os.name == "nt"
                   else ctypes.CDLL("libvulkan.so.1"))
        create, destroy = library.vkCreateInstance, library.vkDestroyInstance
        create.argtypes = [ctypes.POINTER(InstanceInfo), _PTR, ctypes.POINTER(_PTR)]
        destroy.argtypes, destroy.restype = [_PTR, _PTR], None
        enumerate_devices = library.vkEnumeratePhysicalDevices
        enumerate_devices.argtypes = [_PTR, ctypes.POINTER(_UINT), ctypes.POINTER(_PTR)]
        read = library.vkGetPhysicalDeviceProperties2
        read.argtypes, read.restype = [_PTR, ctypes.POINTER(DeviceProperties)], None
    except (OSError, AttributeError):
        return ()
    application = ApplicationInfo(api_version=(1 << 22) | (1 << 12))  # Vulkan 1.1
    info = InstanceInfo(kind=1, application=ctypes.pointer(application))
    instance = _PTR()
    if create(ctypes.byref(info), None, ctypes.byref(instance)):
        return ()
    try:
        count = _UINT()
        if enumerate_devices(instance, ctypes.byref(count), None) or not 1 <= count.value <= 64:
            return ()
        devices = (_PTR * count.value)()
        if enumerate_devices(instance, ctypes.byref(count), devices):
            return ()
        result, seen = [], set()
        for index, adapter in enumerate(devices[:count.value]):
            ident = DeviceId(kind=1000071004)  # VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ID_PROPERTIES
            properties = DeviceProperties(kind=1000059001, next=ctypes.addressof(ident))
            read(adapter, ctypes.byref(properties))
            fields = (_UINT * 5).from_buffer(properties.properties)
            vendor, device_type = fields[2], fields[4]
            uuid = UUID(bytes=bytes(ident.device))
            if device_type in (1, 2) and uuid.int and uuid not in seen:
                result.append((index, vendor, str(uuid)))
                seen.add(uuid)
        return tuple(result)
    finally:
        destroy(instance, None)


def cuda_uuid(index):
    try:
        library = (ctypes.WinDLL("nvcuda.dll", winmode=0x800) if os.name == "nt" else ctypes.CDLL("libcuda.so.1"))
        get_uuid = getattr(library, "cuDeviceGetUuid_v2", None) or library.cuDeviceGetUuid
        get_uuid.argtypes = [ctypes.POINTER(_UUID_BYTES), ctypes.c_int]
        device, value = ctypes.c_int(), _UUID_BYTES()
        if not (library.cuInit(0) or library.cuDeviceGet(ctypes.byref(device), index)
                or get_uuid(ctypes.byref(value), device)):
            return "GPU-" + str(UUID(bytes=bytes(value)))
    except (OSError, AttributeError):
        pass
    return None


if __name__ == "__main__":
    print(json.dumps(vulkan_adapters()))
