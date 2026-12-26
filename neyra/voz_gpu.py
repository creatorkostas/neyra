"""Voz mel front end and encoder written directly for Vulkan compute.

This is not a general ONNX runtime. It runs the pinned Voz v0.5.0 FP16 export and
refuses any other file, so voz.py can fall back to ONNX Runtime. Every shape is
fixed, so each batch size has prerecorded command buffers and a run only copies
the inputs, submits, waits, and copies the result.

Windows commits system memory for every byte of VRAM a process allocates, so the
weights stay visible as committed memory. The upload buffer is freed after loading.
"""
import ctypes
import hashlib
import struct
from pathlib import Path

import numpy as np

from . import vulkan_compute as vk

ENCODER_SHA256 = '5b2630f7e88b9f7c3e35327c2eedbb531958dd119b80988e251a4a21b266a53f'
MEL_SHA256 = '4bb7912417ac818df1b4767732a13db9246e4eb7341045b0a3e59b547d7e4a44'
WEIGHT_BYTES = 1_186_526_720
MAX_BATCH = 4
LAYERS, FRAMES, WIDTH, JOINT = 24, 188, 1024, 640
HOP, HOPS, MEL_FRAMES = 160, 1503, 1500
CHUNK = 32 << 20


def shader_directory(module_path):
    source = module_path.with_name('voz_shaders')
    if source.is_dir():
        return source
    return module_path.parent.parent / 'assets' / 'voz_shaders'


SHADERS = shader_directory(Path(__file__))
# Host buffer, in floats: audio and padded mel mask of every window, then every key bias, then every result.
AUDIO = HOP * HOPS
WINDOW = AUDIO + 1504
KEYS = MAX_BATCH * WINDOW
RESULTS = KEYS + MAX_BATCH * FRAMES
# matmul.comp MODE values.
PLAIN, SILU, RESIDUAL, HALF_RESIDUAL, BIAS_RELU, START_RESIDUAL, RESULT = range(7)


def tensor(graph, name):
    """Read an FP16 initializer stored inside a serialized ONNX graph, without importing onnx."""
    at = graph.index(name.encode() + b'\x4a') + len(name) + 1  # raw_data follows the name
    length = shift = 0
    while True:
        byte = graph[at]
        at += 1
        length |= (byte & 127) << shift
        shift += 7
        if byte < 128:
            return np.frombuffer(graph, '<f2', length // 2, at)


def layout():
    """Byte offsets of the matrices in encoder.weights, which follow graph order."""
    offsets = {'conv0': 0, 'conv2': 4608, 'conv3': 9216, 'conv5': 140288, 'conv6': 144896}
    at = 275968
    for layer in range(LAYERS):
        offsets[f'{layer}.depthwise'] = at
        at += WIDTH * 9 * 2
    offsets['flatten'] = at
    at += 4096 * WIDTH * 2
    for layer in range(LAYERS):
        for name, count in (('ff1.in', 4096 * WIDTH), ('ff1.out', 4096 * WIDTH), ('q', WIDTH * WIDTH), ('k', WIDTH * WIDTH),
                            ('v', WIDTH * WIDTH), ('positions', 8 * 128 * 376), ('attention.out', WIDTH * WIDTH),
                            ('gate', WIDTH * WIDTH), ('value', WIDTH * WIDTH), ('conv.out', WIDTH * WIDTH),
                            ('ff2.in', 4096 * WIDTH), ('ff2.out', 4096 * WIDTH)):
            offsets[f'{layer}.{name}'] = at
            at += count * 2
    offsets['joint'] = at
    assert at + WIDTH * JOINT * 2 == WEIGHT_BYTES
    return offsets


class VozGpu:
    def __init__(self, root, any_gpu=False):
        root = Path(root)
        encoder, mel = (root / 'encoder.onnx').read_bytes(), (root / 'mel.onnx').read_bytes()
        if (hashlib.sha256(encoder).hexdigest() != ENCODER_SHA256 or hashlib.sha256(mel).hexdigest() != MEL_SHA256
                or (root / 'encoder.weights').stat().st_size != WEIGHT_BYTES):
            raise ValueError('The GPU runtime supports only the pinned Voz model.')
        self.device = device = vk.Device()
        try:
            if not (device.discrete or any_gpu):
                raise vk.VulkanError(f'{device.name} is not a discrete GPU.')
            self.name = device.name
            self.offsets = layout()
            extra = self._small_tensors(encoder, mel)
            length = WEIGHT_BYTES + extra.nbytes
            if device.max_range < length:
                raise vk.VulkanError('The GPU cannot address the Voz weights as one buffer.')
            self.weights = vk.Buffer(device, length, vk.STORAGE | vk.TRANSFER_DST, vk.DEVICE_LOCAL)
            self._upload(root / 'encoder.weights', extra)
            self._plan_arena()
            self.host = vk.Buffer(device, 4 * (RESULTS + MAX_BATCH * FRAMES * JOINT), vk.STORAGE | vk.TRANSFER_SRC,
                                  vk.HOST_VISIBLE | vk.HOST_COHERENT | vk.HOST_CACHED)
            self.floats = np.frombuffer(self.host.view(), np.float32)
            self.arena = vk.Buffer(device, self.arena_bytes, vk.STORAGE | vk.TRANSFER_DST, vk.DEVICE_LOCAL)
            self.program = vk.Program(device, [self.weights, self.arena, self.arena, self.host], 32)
            self.pipelines, self.recorded = {}, {}
            for batch in range(1, MAX_BATCH + 1):
                self.recorded[batch] = self._record(batch)
        except BaseException:
            device.close()
            raise

    def _small_tensors(self, encoder, mel):
        """Collect the tensors stored inside the graphs and give them offsets after the weights."""
        parts, at = [], WEIGHT_BYTES

        def add(name, values):
            nonlocal at
            self.offsets[name] = at
            parts.append(values)
            at += values.nbytes
            assert at % 8 == 0

        for name in ('conv0', 'conv2', 'conv3', 'conv5', 'conv6'):
            add(name + '.bias', tensor(encoder, f'inner.inner.pre_encode.{name}.bias'))
        add('flatten.bias', tensor(encoder, 'inner.inner.pre_encode.out.bias'))
        add('joint.bias', tensor(encoder, 'inner.inner.joint_enc.bias'))
        for layer in range(LAYERS):
            prefix = f'inner.inner.layers.{layer}.'
            for name in ('feed_forward1', 'self_att', 'conv', 'feed_forward2', 'out'):
                for kind in ('weight', 'bias'):
                    add(f'{layer}.norm_{name}.{kind}', tensor(encoder, f'{prefix}norm_{name}.{kind}'))
            add(f'{layer}.depthwise.bias', tensor(encoder, prefix + 'conv.depthwise_conv.bias'))
            add(f'{layer}.u', tensor(encoder, f'onnx::Add_{4782 + 31 * layer}'))
            add(f'{layer}.v_bias', tensor(encoder, f'onnx::Add_{4783 + 31 * layer}'))
        # [sample, (real, imaginary), bin] with the 257 bins padded to 260, and [bin, mel band].
        dft = tensor(mel, 'inner.stft.weight').reshape(2, 257, HOP, 4).transpose(3, 2, 0, 1)
        add('mel.dft', np.pad(dft, ((0, 0), (0, 0), (0, 0), (0, 3))).ravel())
        add('mel.filters', tensor(mel, 'inner.mel.weight').reshape(128, 257).T.ravel())
        self.emphasis = float(tensor(mel, 'inner.preemph.weight').reshape(HOP, HOP, 2)[1, 0, 1])
        self.guard, self.eps = (float(tensor(mel, 'inner.' + name)[0]) for name in ('log_guard', 'std_eps'))
        return np.concatenate(parts)

    def _reordered(self, path):
        """Matrices whose stored axis order does not suit the [frequency, channel] layout used here,
        and position tables turned so that each dot product reads consecutive values."""
        def read(name, count):
            return np.fromfile(path, '<f2', count, offset=self.offsets[name])
        for name in ('conv3', 'conv6'):
            yield self.offsets[name], read(name, 256 * 256).reshape(256, 256).T
        for layer in range(LAYERS):
            name = f'{layer}.positions'
            yield self.offsets[name], read(name, 8 * 128 * 376).reshape(8, 128, 376).transpose(0, 2, 1)
        flatten = read('flatten', 4096 * WIDTH).reshape(256, 16, WIDTH)
        yield self.offsets['flatten'], flatten.transpose(1, 0, 2)

    def _upload(self, path, extra):
        """Stream the weights through one small buffer, then free it."""
        device = self.device
        staging = vk.Buffer(device, 2 * CHUNK, vk.TRANSFER_SRC, vk.HOST_VISIBLE | vk.HOST_COHERENT)
        view, commands = staging.view(), [device.commands(), device.commands()]
        for buffer in commands:
            device.end(buffer)
        half, busy = 0, False

        def send(length, target):
            nonlocal half, busy
            if busy:
                device.wait()
            copy = vk.Copy(half * CHUNK, target, length)
            device.begin(commands[half])
            # The patches overwrite ranges copied just before them.
            device.barrier(commands[half], vk.ANY_WRITE, vk.ANY_WRITE)
            device.lib.vkCmdCopyBuffer(commands[half], staging.handle, self.weights.handle, vk.u32(1), ctypes.byref(copy))
            device.end(commands[half])
            device.submit(commands[half])
            half, busy = 1 - half, True

        at = 0
        with open(path, 'rb', buffering=0) as file:
            while at < WEIGHT_BYTES:
                count = file.readinto(view[half * CHUNK:(half + 1) * CHUNK])
                if not count:
                    raise OSError('encoder.weights ended early.')
                send(count, at)
                at += count
        for target, values in [*self._reordered(path), (WEIGHT_BYTES, extra)]:
            data = values.tobytes()
            view[half * CHUNK:half * CHUNK + len(data)] = data
            send(len(data), target)
        device.wait()
        staging.free()

    def _plan_arena(self):
        """Offsets in fp16 vec4 units. The front end runs one window at a time in the scratch area."""
        rows = MAX_BATCH * FRAMES
        self.residual = 0                         # fp32, rows x 1024
        scratch = rows * WIDTH // 2
        quarter = rows * WIDTH // 4
        self.a = scratch
        self.b = [scratch + quarter * (n + 1) for n in range(4)]  # together also one rows x 4096
        layers_end = scratch + 5 * quarter
        self.mel = scratch                        # fp32, 1500 x 128
        self.maps = [scratch + MEL_FRAMES * 128 // 2]
        for frames, bands in ((750, 64), (375, 32), (375, 32), (188, 16)):
            self.maps.append(self.maps[-1] + frames * bands * 64)
        front_end = self.maps[-1] + 188 * 16 * 64
        self.inputs = 2 * max(layers_end, front_end)  # fp32 copy of the host inputs
        self.arena_bytes = 4 * (self.inputs + RESULTS)

    def _pipeline(self, shader, *constants):
        key = (shader, *constants)
        if key not in self.pipelines:
            self.pipelines[key] = self.program.pipeline((SHADERS / f'{shader}.spv').read_bytes(), constants)
        return self.pipelines[key]

    def _record(self, batch):
        """Command buffers for one batch size: one per window, then one per three layers."""
        device, program, recorded, rows = self.device, self.program, [], batch * FRAMES
        commands = None

        def w(name):
            return self.offsets[name] // 8

        def start():
            nonlocal commands
            commands = device.commands()
            program.bind(commands)
            device.barrier(commands, vk.ANY_WRITE, vk.SHADER)
            recorded.append(commands)

        def run(shader, groups, push, *constants, barrier=True):
            program.dispatch(commands, self._pipeline(shader, *constants), push, (*groups, 1, 1)[:3])
            if barrier:
                device.barrier(commands)

        def matmul(mode, name, x, y, k, m, bias=0, count=rows, barrier=True):
            # Tile heights measured on RDNA2: tall tiles need enough rows or wide outputs to fill the GPU.
            tile = 12 if count > 2 * FRAMES or m == 4096 else 8
            run('matmul', (-(-m // 256), -(-count // tile)), struct.pack('7I', w(name), x, y, count, k, m, bias),
                tile, mode, barrier=barrier)

        def norm(layer, name, in_place=0):
            prefix = f'{layer}.norm_{name}.'
            target = self.residual if in_place else self.a
            run('norm', (rows,), struct.pack('4I', self.residual, target, w(prefix + 'weight'), w(prefix + 'bias')), in_place)

        def feed_forward(layer, name, norm_name):
            norm(layer, norm_name)
            matmul(SILU, f'{layer}.{name}.in', self.a, self.b[0], WIDTH, 4096)
            matmul(HALF_RESIDUAL, f'{layer}.{name}.out', self.b[0], self.residual, 4096, WIDTH)

        maps = self.maps
        for n in range(batch):
            audio = self.inputs + n * WINDOW
            start()
            if n == 0:
                # Shaders read host memory uncached over PCIe, so copy the inputs once.
                for at, count in ((0, batch * WINDOW), (KEYS, rows)):
                    copy = vk.Copy(4 * at, 4 * (self.inputs + at), 4 * count)
                    device.lib.vkCmdCopyBuffer(commands, self.host.handle, self.arena.handle, vk.u32(1), ctypes.byref(copy))
                device.barrier(commands, vk.ANY_WRITE, vk.SHADER)
            run('logmel', (MEL_FRAMES,), struct.pack('5I2f', audio, self.mel // 2, w('mel.dft'), w('mel.filters'), HOPS, self.emphasis, self.guard))
            run('mel_norm', (128,), struct.pack('2If', self.mel * 2, audio + AUDIO, self.eps))

            def conv2d(name, x, y, frames, bands, first=0):
                run('conv2d', (bands // 2, (frames + 1) // 2),
                    struct.pack('6I', x, y, self.offsets[name] // 2, w(name + '.bias'), frames, bands), first)

            conv2d('conv0', self.mel * 2, maps[0], MEL_FRAMES, 128, 1)
            conv2d('conv2', maps[0], maps[1], 750, 64)
            matmul(BIAS_RELU, 'conv3', maps[1], maps[2], 256, 256, w('conv3.bias'), 375 * 32)
            conv2d('conv5', maps[2], maps[3], 375, 32)
            matmul(BIAS_RELU, 'conv6', maps[3], maps[4], 256, 256, w('conv6.bias'), 188 * 16)
            matmul(START_RESIDUAL, 'flatten', maps[4], self.residual + n * FRAMES * 256, 4096, WIDTH, w('flatten.bias'), FRAMES)
        for layer in range(LAYERS):
            if layer % 3 == 0:
                start()
            feed_forward(layer, 'ff1', 'feed_forward1')
            norm(layer, 'self_att')
            for index, name in enumerate('qkv'):
                matmul(PLAIN, f'{layer}.{name}', self.a, self.b[index], WIDTH, WIDTH, barrier=name == 'v')
            run('attention', (rows, 8), struct.pack(
                '8I', *self.b[:3], self.a, w(f'{layer}.u'), w(f'{layer}.v_bias'), w(f'{layer}.positions'), self.inputs + KEYS))
            matmul(RESIDUAL, f'{layer}.attention.out', self.a, self.residual, WIDTH, WIDTH)
            norm(layer, 'conv')
            for index, name in enumerate(('gate', 'value')):
                matmul(PLAIN, f'{layer}.{name}', self.a, self.b[index], WIDTH, WIDTH, barrier=name == 'value')
            run('glu_conv', (4, rows), struct.pack('5I', self.b[0], self.b[1], self.a, self.offsets[f'{layer}.depthwise'] // 2,
                                                  w(f'{layer}.depthwise.bias')))
            matmul(RESIDUAL, f'{layer}.conv.out', self.a, self.residual, WIDTH, WIDTH)
            feed_forward(layer, 'ff2', 'feed_forward2')
            norm(layer, 'out', in_place=layer < LAYERS - 1)
        matmul(RESULT, 'joint', self.a, RESULTS // 4, WIDTH, JOINT, w('joint.bias'), barrier=False)
        device.barrier(commands, vk.SHADER, vk.HOST_READ)
        for buffer in recorded:
            device.end(buffer)
        return recorded

    def run(self, rows, mask, bias):
        """Encode 1-4 framed windows; returns float32 [batch, 640, 1, 188] like encoder.onnx."""
        batch = len(rows)
        for n in range(batch):
            at = n * WINDOW
            self.floats[at:at + AUDIO] = rows[n].ravel()
            self.floats[at + AUDIO:at + AUDIO + MEL_FRAMES] = mask[n].ravel()
            self.floats[KEYS + n * FRAMES:KEYS + (n + 1) * FRAMES] = bias[n].ravel()
        self.device.submit(*self.recorded[batch])
        self.device.wait()
        result = self.floats[RESULTS:RESULTS + batch * FRAMES * JOINT].reshape(batch, FRAMES, JOINT)
        return result.transpose(0, 2, 1)[:, :, None, :].copy()

    def close(self):
        self.device.close()
