"""Minimal Vulkan 1.2 compute access through ctypes: buffers, pipelines, command buffers.

Only what voz_gpu.py needs. The loader (vulkan-1.dll / libvulkan.so.1) ships with
GPU drivers, so there is no package to install and no native code to build.
"""
import ctypes as C
import sys

u32, u64, size, ptr, text = C.c_uint32, C.c_uint64, C.c_size_t, C.c_void_p, C.c_char_p
WHOLE = 2 ** 64 - 1
DEVICE_LOCAL, HOST_VISIBLE, HOST_COHERENT, HOST_CACHED = 1, 2, 4, 8
STORAGE, TRANSFER_SRC, TRANSFER_DST = 0x20, 1, 2
# Barrier sides as (pipeline stage, access mask).
SHADER, ANY_WRITE, HOST_READ = (0x800, 0x60), (0x10000, 0x10000), (0x4000, 0x2000)
ANY_ACCESS = (0x10000, 0x18000)


class VulkanError(RuntimeError):
    pass


def struct(name, fields, kind=None):
    """A ctypes structure; ``kind`` adds and fills the sType/pNext header."""
    header = [('sType', u32), ('pNext', ptr)] if kind is not None else []
    cls = type(name, (C.Structure,), {'_fields_': header + fields})
    if kind is None:
        return cls
    return lambda **values: cls(sType=kind, **values)


AppInfo = struct('AppInfo', [('app', text), ('appVersion', u32), ('engine', text), ('engineVersion', u32), ('api', u32)], 0)
InstanceInfo = struct('InstanceInfo', [('flags', u32), ('app', ptr), ('layerCount', u32), ('layers', ptr), ('extCount', u32), ('exts', ptr)], 1)
QueueInfo = struct('QueueInfo', [('flags', u32), ('family', u32), ('count', u32), ('priorities', ptr)], 2)
DeviceInfo = struct('DeviceInfo', [('flags', u32), ('queueCount', u32), ('queues', ptr), ('layerCount', u32), ('layers', ptr), ('extCount', u32), ('exts', ptr), ('features', ptr)], 3)
SubmitInfo = struct('SubmitInfo', [('waitCount', u32), ('waits', ptr), ('stages', ptr), ('count', u32), ('buffers', ptr), ('signalCount', u32), ('signals', ptr)], 4)
AllocateInfo = struct('AllocateInfo', [('size', u64), ('type', u32)], 5)
FenceInfo = struct('FenceInfo', [('flags', u32)], 8)
BufferInfo = struct('BufferInfo', [('flags', u32), ('size', u64), ('usage', u32), ('sharing', u32), ('familyCount', u32), ('families', ptr)], 12)
ShaderInfo = struct('ShaderInfo', [('flags', u32), ('size', size), ('code', ptr)], 16)
ComputePipelineInfo = struct('ComputePipelineInfo', [
    ('flags', u32), ('pad', u32), ('stageType', u32), ('stageNext', ptr), ('stageFlags', u32), ('stage', u32), ('module', u64),
    ('entry', text), ('special', ptr), ('layout', u64), ('base', u64), ('baseIndex', C.c_int32)], 29)
PipelineLayoutInfo = struct('PipelineLayoutInfo', [('flags', u32), ('setCount', u32), ('sets', ptr), ('pushCount', u32), ('pushes', ptr)], 30)
SetLayoutInfo = struct('SetLayoutInfo', [('flags', u32), ('count', u32), ('bindings', ptr)], 32)
PoolInfo = struct('PoolInfo', [('flags', u32), ('maxSets', u32), ('count', u32), ('sizes', ptr)], 33)
SetInfo = struct('SetInfo', [('pool', u64), ('count', u32), ('layouts', ptr)], 34)
WriteSet = struct('WriteSet', [('set', u64), ('binding', u32), ('element', u32), ('count', u32), ('type', u32), ('images', ptr), ('buffers', ptr), ('views', ptr)], 35)
CommandPoolInfo = struct('CommandPoolInfo', [('flags', u32), ('family', u32)], 39)
CommandInfo = struct('CommandInfo', [('pool', u64), ('level', u32), ('count', u32)], 40)
BeginInfo = struct('BeginInfo', [('flags', u32), ('inheritance', ptr)], 42)
MemoryBarrier = struct('MemoryBarrier', [('src', u32), ('dst', u32)], 46)
Features2 = struct('Features2', [('core', u32 * 55)], 1000059000)
# Vulkan11Features and Vulkan12Features begin with the flags used here.
Features11 = struct('Features11', [('bits', u32 * 12)], 49)
Features12 = struct('Features12', [('bits', u32 * 47)], 51)
Binding = struct('Binding', [('binding', u32), ('type', u32), ('count', u32), ('stages', u32), ('samplers', ptr)])
PoolSize = struct('PoolSize', [('type', u32), ('count', u32)])
PushRange = struct('PushRange', [('stages', u32), ('offset', u32), ('size', u32)])
DescriptorBuffer = struct('DescriptorBuffer', [('buffer', u64), ('offset', u64), ('range', u64)])
Requirements = struct('Requirements', [('size', u64), ('alignment', u64), ('types', u32)])
Copy = struct('Copy', [('src', u64), ('dst', u64), ('size', u64)])
SpecEntry = struct('SpecEntry', [('id', u32), ('offset', u32), ('size', size)])
SpecInfo = struct('SpecInfo', [('count', u32), ('entries', ptr), ('size', size), ('data', ptr)])
QueueFamily = struct('QueueFamily', [('flags', u32), ('count', u32), ('timestampBits', u32), ('granularity', u32 * 3)])
MemoryType = struct('MemoryType', [('flags', u32), ('heap', u32)])
MemoryHeap = struct('MemoryHeap', [('size', u64), ('flags', u32)])
MemoryProperties = struct('MemoryProperties', [('typeCount', u32), ('types', MemoryType * 32), ('heapCount', u32), ('heaps', MemoryHeap * 16)])


class Buffer:
    def __init__(self, device, length, usage, flags):
        self.device, self.length, self.address = device, length, None
        self.handle = device.create('Buffer', BufferInfo(size=length, usage=usage))
        need = Requirements()
        device.call('vkGetBufferMemoryRequirements', self.handle, C.byref(need))
        self.memory = u64()
        kind = device.memory_type(need.types, flags)
        device.call('vkAllocateMemory', C.byref(AllocateInfo(size=need.size, type=kind)), None, C.byref(self.memory))
        device.owned.insert(0, ('vkFreeMemory', self.memory))  # after every buffer is gone
        device.call('vkBindBufferMemory', self.handle, self.memory, u64(0))
        if flags & HOST_VISIBLE:
            address = ptr()
            device.call('vkMapMemory', self.memory, u64(0), u64(WHOLE), u32(0), C.byref(address))
            self.address = address.value

    def view(self):
        """Writable memoryview of a host-visible buffer. Do not use it after free()."""
        return memoryview((C.c_char * self.length).from_address(self.address)).cast('B')

    def free(self):
        """Return the memory now instead of at device close."""
        for entry in (('vkDestroyBuffer', self.handle), ('vkFreeMemory', self.memory)):
            self.device.owned.remove(entry)
            self.device.call(*entry, None)


class Device:
    """One compute queue on the best GPU that has the features the shaders need."""

    handle = instance = None

    def __init__(self):
        try:
            self.lib = C.WinDLL('vulkan-1.dll') if sys.platform == 'win32' else C.CDLL('libvulkan.so.1')
        except OSError as error:
            raise VulkanError('The Vulkan loader is not installed.') from error
        self.owned = []  # (destroy function, handle), destroyed in reverse order
        try:
            self._open()
        except BaseException:
            self.close()
            raise

    def check(self, name, result):
        if result:
            raise VulkanError(f'{name} failed with VkResult {C.c_int32(result).value}.')

    def call(self, name, *arguments):
        """Call a device function. Functions returning void leave junk, so they are not checked."""
        function = getattr(self.lib, name)
        void = name.startswith(('vkCmd', 'vkDestroy', 'vkFree', 'vkGetBuffer', 'vkUpdate'))
        function.restype = None if void else C.c_int32
        result = function(self.handle, *arguments)
        if not void:
            self.check(name, result)

    def create(self, name, info):
        """Create a device object that lives until close()."""
        handle = u64()
        self.call('vkCreate' + name, C.byref(info), None, C.byref(handle))
        self.owned.append(('vkDestroy' + name, handle))
        return handle

    def _open(self):
        lib = self.lib
        instance, app = ptr(), AppInfo(app=b'Neyra', api=(1 << 22) | (2 << 12))
        self.check('vkCreateInstance', lib.vkCreateInstance(C.byref(InstanceInfo(app=C.addressof(app))), None, C.byref(instance)))
        self.instance = instance
        count = u32()
        self.check('vkEnumeratePhysicalDevices', lib.vkEnumeratePhysicalDevices(instance, C.byref(count), None))
        gpus = (ptr * count.value)()
        self.check('vkEnumeratePhysicalDevices', lib.vkEnumeratePhysicalDevices(instance, C.byref(count), gpus))
        usable = []
        for gpu in map(ptr, gpus):
            raw = (C.c_ubyte * 2048)()  # VkPhysicalDeviceProperties, read by offset
            lib.vkGetPhysicalDeviceProperties(gpu, raw)
            word = lambda at: int.from_bytes(bytes(raw[at:at + 4]), 'little')
            if word(0) < (1 << 22) | (2 << 12):
                continue
            f12 = Features12()
            f11 = Features11(pNext=C.addressof(f12))
            lib.vkGetPhysicalDeviceFeatures2(gpu, C.byref(Features2(pNext=C.addressof(f11))))
            # maxStorageBufferRange is limits + 28; shaderFloat16 and storageBuffer16BitAccess are feature bits.
            if not (f11.bits[0] and f12.bits[7]):
                continue
            rank = {2: 0, 1: 1}.get(word(16), 2)  # discrete, then integrated
            usable.append((rank, len(usable), gpu, bytes(raw[20:276]).split(b'\0')[0].decode(errors='replace'), word(296 + 28)))
        if not usable:
            raise VulkanError('No Vulkan 1.2 GPU with 16-bit shader support.')
        rank, _, self.gpu, self.name, self.max_range = min(usable)
        self.discrete = rank == 0
        self.memory = MemoryProperties()
        lib.vkGetPhysicalDeviceMemoryProperties(self.gpu, C.byref(self.memory))
        lib.vkGetPhysicalDeviceQueueFamilyProperties(self.gpu, C.byref(count), None)
        families = (QueueFamily * count.value)()
        lib.vkGetPhysicalDeviceQueueFamilyProperties(self.gpu, C.byref(count), families)
        compute = [i for i, f in enumerate(families) if f.flags & 2]
        if not compute:
            raise VulkanError('The GPU has no compute queue.')
        # Prefer a compute-only family so the desktop compositor is not held up.
        family = min(compute, key=lambda i: families[i].flags & 1)
        priority = C.c_float(1)
        queue = QueueInfo(family=family, count=1, priorities=C.addressof(priority))
        f12 = Features12()
        f12.bits[7] = 1  # shaderFloat16
        f11 = Features11(pNext=C.addressof(f12))
        f11.bits[0] = 1  # storageBuffer16BitAccess
        device = ptr()
        info = DeviceInfo(pNext=C.addressof(f11), queueCount=1, queues=C.addressof(queue))
        self.check('vkCreateDevice', lib.vkCreateDevice(self.gpu, C.byref(info), None, C.byref(device)))
        self.handle = device
        self.queue = ptr()
        lib.vkGetDeviceQueue(device, u32(family), u32(0), C.byref(self.queue))
        self.pool = self.create('CommandPool', CommandPoolInfo(flags=2, family=family))
        self.fence = self.create('Fence', FenceInfo())

    def memory_type(self, allowed, flags):
        for index in range(self.memory.typeCount):
            if allowed >> index & 1 and self.memory.types[index].flags & flags == flags:
                return index
        raise VulkanError('The GPU has no suitable memory type.')

    def commands(self):
        """Allocate a command buffer and start recording it."""
        commands = ptr()
        self.call('vkAllocateCommandBuffers', C.byref(CommandInfo(pool=self.pool, count=1)), C.byref(commands))
        self.begin(commands)
        return commands

    def begin(self, commands):
        self.check('vkBeginCommandBuffer', self.lib.vkBeginCommandBuffer(commands, C.byref(BeginInfo())))

    def end(self, commands):
        self.check('vkEndCommandBuffer', self.lib.vkEndCommandBuffer(commands))

    def barrier(self, commands, before=SHADER, after=SHADER):
        """Make writes of the ``before`` (stage, access) pair visible to ``after``."""
        info = MemoryBarrier(src=before[1], dst=after[1])
        self.lib.vkCmdPipelineBarrier(commands, u32(before[0]), u32(after[0]), u32(0), u32(1), C.byref(info), u32(0), None, u32(0), None)

    def submit(self, *buffers):
        """Submit command buffers one by one, so a slow GPU never hits the driver's hang timer."""
        for commands in buffers:
            info = SubmitInfo(count=1, buffers=C.addressof(commands))
            fence = self.fence if commands is buffers[-1] else None
            self.check('vkQueueSubmit', self.lib.vkQueueSubmit(self.queue, u32(1), C.byref(info), fence))

    def wait(self, timeout=30):
        self.call('vkWaitForFences', u32(1), C.byref(self.fence), u32(1), u64(int(timeout * 1e9)))
        self.call('vkResetFences', u32(1), C.byref(self.fence))

    def close(self):
        """Free the device and everything allocated from it."""
        if self.handle:
            self.lib.vkDeviceWaitIdle(self.handle)
            for name, handle in reversed(self.owned):
                self.call(name, handle, None)
            self.owned.clear()
            self.lib.vkDestroyDevice(self.handle, None)
            self.handle = None
        if self.instance:
            self.lib.vkDestroyInstance(self.instance, None)
            self.instance = None

    __del__ = close


class Program:
    """One descriptor set over fixed storage buffers, and the pipelines that use it."""

    def __init__(self, device, buffers, push_size):
        self.device, count = device, len(buffers)
        bindings = (Binding * count)(*[Binding(i, 7, 1, 0x20, None) for i in range(count)])
        set_layout = device.create('DescriptorSetLayout', SetLayoutInfo(count=count, bindings=C.addressof(bindings)))
        push = PushRange(0x20, 0, push_size)
        self.layout = device.create('PipelineLayout', PipelineLayoutInfo(
            setCount=1, sets=C.addressof(set_layout), pushCount=1, pushes=C.addressof(push)))
        sizes = PoolSize(7, count)
        pool = device.create('DescriptorPool', PoolInfo(maxSets=1, count=1, sizes=C.addressof(sizes)))
        self.set = u64()
        device.call('vkAllocateDescriptorSets', C.byref(SetInfo(pool=pool, count=1, layouts=C.addressof(set_layout))), C.byref(self.set))
        for index, buffer in enumerate(buffers):
            whole = DescriptorBuffer(buffer.handle, 0, WHOLE)
            device.call('vkUpdateDescriptorSets', u32(1), C.byref(WriteSet(
                set=self.set, binding=index, count=1, type=7, buffers=C.addressof(whole))), u32(0), None)

    def pipeline(self, code, constants=()):
        """Compile SPIR-V ``code`` with specialization constants 0, 1, ..."""
        device, module, handle = self.device, u64(), u64()
        words = C.create_string_buffer(code, len(code))
        device.call('vkCreateShaderModule', C.byref(ShaderInfo(size=len(code), code=C.addressof(words))), None, C.byref(module))
        count = len(constants)
        data = (u32 * max(1, count))(*constants)
        entries = (SpecEntry * max(1, count))(*[SpecEntry(i, i * 4, 4) for i in range(count)])
        special = SpecInfo(count, C.addressof(entries), count * 4, C.addressof(data))
        info = ComputePipelineInfo(stageType=18, stage=0x20, module=module, entry=b'main', special=C.addressof(special), layout=self.layout)
        try:
            device.call('vkCreateComputePipelines', u64(0), u32(1), C.byref(info), None, C.byref(handle))
        finally:
            device.call('vkDestroyShaderModule', module, None)
        device.owned.append(('vkDestroyPipeline', handle))
        return handle

    def bind(self, commands):
        self.device.lib.vkCmdBindDescriptorSets(commands, u32(1), self.layout, u32(0), u32(1), C.byref(self.set), u32(0), None)

    def dispatch(self, commands, pipeline, push, groups):
        lib = self.device.lib
        lib.vkCmdBindPipeline(commands, u32(1), pipeline)
        lib.vkCmdPushConstants(commands, self.layout, u32(0x20), u32(0), u32(len(push)), push)
        lib.vkCmdDispatch(commands, *map(u32, groups))
