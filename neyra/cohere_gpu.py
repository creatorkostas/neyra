"""All of Cohere Transcribe written directly for Vulkan compute.

The mel front end, encoder, decoder and both word timing heads run on the GPU, with every
weight in video memory and no ONNX Runtime in the process. This is not a general ONNX
runtime: it runs the pinned 4-bit export and refuses any other file, so cohere.py can fall
back to ONNX Runtime. Quantized weights stay 4-bit and are decoded in the matmul shader.
Up to four chunks of long audio are decoded side by side.
"""
import ctypes
import hashlib
import struct
from pathlib import Path

import numpy as np

from . import vulkan_compute as vk

ENCODER_SHA256 = '785079b9d128be0c60875457f9d532d54a3877f9872a508618951c5806341030'
ENCODER_BYTES = 423022036
DECODER_SHA256 = '4cfefda868de8c21a6dc61f1b02866fa9a6a2a6adc665f3fa2ed7d7d4aae2a87'
DECODER_BYTES = 119590912
LAYERS, DECODER_LAYERS, WIDTH, HEADS, HEAD, OUTPUT = 24, 4, 768, 8, 96, 1024
VOCABULARY, ALIGNMENT, ALIGNMENT_PADDED, SUB = 16384, 14965, 14968, 256
LANES = 4
BLOCKS = 4  # of the word boundary head
STEPS = 8  # decoder tokens per submission
MAX_TOKENS = 512
MAX_LABELS = 512
MAX_SAMPLES = 35 * 16_000
MAX_MEL = MAX_SAMPLES // 160
MAX_T = 440
GUARD = 2 ** -24
CHUNK = 8 << 20
# Host buffer, in floats: the padded audio, decoder state to upload, alignment labels, results.
AUDIO = MAX_SAMPLES + 512
STATE = AUDIO
STATE_SIZE = 4 + LANES + MAX_TOKENS * LANES  # step, padding, frames per lane, tokens
LABELS = STATE + STATE_SIZE
RESULT_AT = (LABELS + MAX_LABELS + 3) // 4 * 4
RESULT_SIZE = MAX_T * MAX_LABELS
# emit.glsl MODE values.
PLAIN, SILU, GATE, RESIDUAL, HALF_RESIDUAL, START_RESIDUAL, RESULT, PLAIN_BIAS, GELU = range(9)


def shader_directory(module_path):
    source = module_path.with_name('cohere_shaders')
    if source.is_dir():
        return source
    return module_path.parent.parent / 'assets' / 'cohere_shaders'


SHADERS = shader_directory(Path(__file__))


def fields(data):
    """(number, value) of every field of one serialized protobuf message."""
    at, end = 0, len(data)

    def varint():
        nonlocal at
        value = shift = 0
        while True:
            byte = data[at]
            at += 1
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value

    while at < end:
        key = varint()
        kind = key & 7
        if kind == 0:
            yield key >> 3, varint()
        else:
            length = varint() if kind == 2 else 8 if kind == 1 else 4
            yield key >> 3, data[at:at + length]
            at += length


def read_graph(model):
    """Initializers and node inputs of a pinned graph, without importing onnx (47 MB)."""
    tensors, nodes = {}, {}
    graph = next(value for number, value in fields(memoryview(model)) if number == 7)
    for number, message in fields(graph):
        if number == 1:  # node
            inputs, outputs = [], []
            for field, value in fields(message):
                if field == 1:
                    inputs.append(bytes(value).decode())
                elif field == 2:
                    outputs.append(bytes(value).decode())
            nodes.update(dict.fromkeys(outputs, inputs))
        elif number == 5:  # initializer
            tensor = {}
            for field, value in fields(message):
                if field == 8:
                    name = bytes(value).decode()
                elif field == 9:
                    tensor['raw'] = value
                elif field == 13:  # external_data key and value
                    entry = dict(fields(value))
                    tensor[bytes(entry[1]).decode()] = bytes(entry[2]).decode()
            tensors[name] = tensor
    return tensors, nodes


def quantized(weights, scales, outputs, inputs):
    """MatMulNBits storage, [output, block, 16 bytes], to the order matmul4.comp reads."""
    blocks = inputs // 32
    words = np.frombuffer(weights, '<u4').reshape(outputs // 4, 4, blocks, 4).transpose(0, 2, 3, 1)
    scale = np.frombuffer(scales, '<f4').reshape(outputs // 4, 4, blocks).transpose(0, 2, 1)
    return words.tobytes(), scale.tobytes()


def rotary(positions, head):
    angle = np.outer(np.arange(positions), 10000. ** -(np.arange(0, head, 2) / head))
    return np.cos(angle).astype(np.float32), np.sin(angle).astype(np.float32)


def tables():
    """DFT basis with the Hann window baked in, mel filters, and rotary cosines and sines."""
    from .cohere import MEL
    angle = 2 * np.pi * np.outer(np.arange(400), np.arange(260)) / 512
    window = np.hanning(400)[:, None]
    dft = np.concatenate((np.cos(angle) * window, np.sin(angle) * window), axis=1).astype(np.float32)
    encoder, decoder = rotary(MAX_T, HEAD), rotary(MAX_TOKENS, 128)
    return {'dft': dft, 'filters': MEL.T.astype(np.float32), 'cos': encoder[0], 'sin': encoder[1],
            'decoder.cos': decoder[0], 'decoder.sin': decoder[1], 'zero': np.zeros(VOCABULARY, np.float32)}


class Source:
    """One pinned graph and its external data, read tensor by tensor."""

    def __init__(self, path, digest, size):
        model = path.read_bytes()
        data = path.with_name(path.name + '_data')
        if hashlib.sha256(model).hexdigest() != digest or data.stat().st_size != size:
            raise ValueError('The GPU runtime supports only the pinned Cohere model.')
        self.model, self.data = model, data

    def __enter__(self):
        self.tensors, self.nodes = read_graph(self.model)
        self.file = open(self.data, 'rb')
        return self

    def __exit__(self, *_):
        self.file.close()

    def raw(self, name):
        tensor = self.tensors[name]
        if 'raw' in tensor:
            return tensor['raw']
        self.file.seek(int(tensor.get('offset', 0)))
        return self.file.read(int(tensor['length']))

    def floats(self, name):
        return np.frombuffer(self.raw(name), '<f4')


class Plan:
    """(name, bytes, producer) of every buffer region; tensors are read only when uploaded."""

    def __init__(self):
        self.items = []

    def add(self, name, length, produce):
        self.items.append((name, length, produce))

    def floats(self, name, source, tensor, count, kind=np.float32):
        self.add(name, count * np.dtype(kind).itemsize, lambda: source.floats(tensor).astype(kind).tobytes())

    def dense(self, name, source, tensor, outputs, inputs):
        # Stored as [output, input, ...]; matmul.comp reads [input, output]. A 5-wide
        # convolution is one matrix over five unfolded frames, so the taps come first.
        def produce():
            values = source.floats(tensor).reshape(outputs, inputs // 5 if inputs == 1280 else inputs, -1)
            padded = np.zeros((inputs, (outputs + 3) // 4 * 4), np.float16)
            padded[:, :outputs] = values.transpose(2, 1, 0).reshape(inputs, outputs)
            return padded.tobytes()

        self.add(name, inputs * ((outputs + 3) // 4 * 4) * 2, produce)

    def matrix(self, name, source, output, outputs, inputs):
        """A MatMulNBits node, found by the name of its output."""
        _, weights, scales = source.nodes[output]
        cache = {}

        def produce(part):
            if not cache:
                cache.update(zip('ws', quantized(source.raw(weights), source.raw(scales), outputs, inputs)))
            return cache.pop(part)

        self.add(name, outputs * inputs // 2, lambda: produce('w'))
        self.add(name + '.scales', outputs * inputs // 32 * 4, lambda: produce('s'))


def plan_encoder(plan, source):
    sub = 'encoder.subsampler.layers.'
    for name, index in (('conv0', 0), ('conv2', 2), ('pw3', 3), ('conv5', 5), ('pw6', 6)):
        if name.startswith('pw'):
            plan.dense(name, source, f'{sub}{index}.weight', 256, 256)
        else:
            plan.floats(name, source, f'{sub}{index}.weight', 256 * 9, np.float16)
        plan.floats(name + '.bias', source, f'{sub}{index}.bias', 256)
    plan.matrix('linear', source, '/subsampler/linear/MatMul_output_0', WIDTH, 4096)
    plan.floats('linear.bias', source, 'encoder.subsampler.linear.bias', WIDTH)
    for layer in range(LAYERS):
        node, prefix = f'/layers.{layer}/', f'encoder.layers.{layer}.'
        for norm in ('feed_forward1', 'self_att', 'conv', 'feed_forward2'):
            plan.floats(f'{layer}.norm_{norm}', source, f'{prefix}norm_{norm}.weight', WIDTH)
        for ff in ('feed_forward1', 'feed_forward2'):
            for part, outputs, inputs in (('gate_proj', 2304, WIDTH), ('up_proj', 2304, WIDTH), ('down_proj', WIDTH, 2304)):
                plan.matrix(f'{layer}.{ff}.{part}', source, f'{node}{ff}/{part}/MatMul_output_0', outputs, inputs)
                plan.floats(f'{layer}.{ff}.{part}.bias', source, f'{prefix}{ff}.{part}.bias', outputs)
        for part in ('q_proj', 'k_proj', 'v_proj', 'o_proj'):
            plan.matrix(f'{layer}.{part}', source, f'{node}self_attn/{part}/MatMul_output_0', WIDTH, WIDTH)
        plan.floats(f'{layer}.o_proj.bias', source, prefix + 'self_attn.o_proj.bias', WIDTH)
        for part in ('q_norm', 'k_norm'):
            plan.floats(f'{layer}.{part}', source, f'{prefix}self_attn.{part}.weight', HEAD)
        for part, outputs in (('pointwise_conv1', 2 * WIDTH), ('pointwise_conv2', WIDTH)):
            plan.dense(f'{layer}.{part}', source, f'{prefix}conv.{part}.weight', outputs, WIDTH)
            plan.floats(f'{layer}.{part}.bias', source, f'{prefix}conv.{part}.bias', outputs)
        _, weight, bias = source.nodes[f'{node}conv/depthwise_conv/Conv_output_0']
        plan.floats(f'{layer}.depthwise', source, weight, WIDTH * 9, np.float16)
        plan.floats(f'{layer}.depthwise.bias', source, bias, WIDTH)
    plan.floats('out_norm', source, 'encoder.out_norm.weight', WIDTH)
    plan.matrix('projection', source, 'last_hidden_state', OUTPUT, WIDTH)


def plan_heads(plan, source):
    head = 'alignment.word_timestamp_head.8.'
    plan.dense('word', source, head + 'weight', ALIGNMENT, WIDTH)
    plan.floats('boundary.sub', source, 'alignment.projector.subframe_embeddings', 8 * SUB)
    plan.matrix('boundary.projection', source, '/alignment/projector/encoder_projection/MatMul_output_0', SUB, WIDTH)
    plan.floats('boundary.projection.bias', source, 'alignment.projector.encoder_projection.bias', SUB)

    def mel():
        # [output, mel band, tap] to [band, tap, output vec4].
        values = source.floats('alignment.projector.mel_projection.weight').reshape(SUB, 128, 5)
        return values.transpose(1, 2, 0).tobytes()

    plan.add('boundary.mel', 128 * 5 * SUB * 4, mel)
    plan.floats('boundary.mel.bias', source, 'alignment.projector.mel_projection.bias', SUB)
    for block in range(4):
        prefix = f'alignment.word_boundary_head.blocks.{block}.'
        for part, suffix in (('scale', 'Mul'), ('shift', 'Add')):
            node = source.nodes[f'/alignment/word_boundary_head/blocks.{block}/norm/{suffix}_output_0']
            plan.floats(f'boundary.{block}.{part}', source, node[1], SUB)
        plan.dense(f'boundary.{block}.conv', source, prefix + 'conv.weight', SUB, 5 * SUB)
        plan.floats(f'boundary.{block}.conv.bias', source, prefix + 'conv.bias', SUB)
        plan.dense(f'boundary.{block}.pointwise', source, prefix + 'pointwise_conv.weight', SUB, SUB)
        plan.floats(f'boundary.{block}.pointwise.bias', source, prefix + 'pointwise_conv.bias', SUB)
    prefix = 'alignment.word_boundary_head.classifier.'
    plan.dense('boundary.classifier', source, prefix + 'weight', 2, SUB)
    plan.add('boundary.classifier.bias', 16, lambda: np.pad(source.floats(prefix + 'bias'), (0, 2)).tobytes())
    plan.add('word.bias', ALIGNMENT_PADDED * 4, lambda: np.pad(
        source.floats(head + 'bias'), (0, ALIGNMENT_PADDED - ALIGNMENT), constant_values=-1e4).tobytes())


def plan_decoder(plan, source):
    plan.floats('embedding', source, 'decoder.embed_tokens.weight', VOCABULARY * OUTPUT, np.float16)
    for layer in range(DECODER_LAYERS):
        node, prefix, name = f'/layers.{layer}/', f'decoder.layers.{layer}.', f'd{layer}.'
        for norm in ('input_layernorm', 'post_attention_layernorm', 'final_layernorm'):
            plan.floats(name + norm, source, f'{prefix}{norm}.weight', OUTPUT)
        for part, outputs in (('q_proj', OUTPUT), ('k_proj', 512), ('v_proj', 512), ('o_proj', OUTPUT)):
            plan.matrix(f'{name}self.{part}', source, f'{node}self_attn/{part}/MatMul_output_0', outputs, OUTPUT)
        for part in ('q_proj', 'o_proj'):
            plan.matrix(f'{name}cross.{part}', source, f'{node}encoder_attn/{part}/MatMul_output_0', OUTPUT, OUTPUT)
        # The export computes the cross keys and values once, in nodes outside the layer.
        suffix = f'_{layer}' if layer else ''
        for part, key in (('k_proj', 'k_proj'), ('v_proj', 'v_proj')):
            plan.matrix(f'{name}cross.{part}', source, f'/{key}{suffix}/MatMul_output_0', OUTPUT, OUTPUT)
        for part in ('q_norm', 'k_norm'):
            plan.floats(f'{name}self.{part}', source, f'{prefix}self_attn.{part}.weight', 128)
            plan.floats(f'{name}cross.{part}', source, f'{prefix}encoder_attn.{part}.weight', 128)
        for part, outputs, inputs in (('gate_proj', 3072, OUTPUT), ('up_proj', 3072, OUTPUT), ('down_proj', OUTPUT, 3072)):
            plan.matrix(name + part, source, f'{node}mlp/{part}/MatMul_output_0', outputs, inputs)
    plan.floats('norm', source, 'decoder.norm.weight', OUTPUT)
    plan.matrix('lm_head', source, 'logits', VOCABULARY, OUTPUT)


class CohereGpu:
    def __init__(self, root):
        root = Path(root)
        encoder = Source(root / 'onnx/encoder_model_q4.onnx', ENCODER_SHA256, ENCODER_BYTES)
        decoder = Source(root / 'onnx/decoder_model_merged_q4.onnx', DECODER_SHA256, DECODER_BYTES)
        self.device = device = vk.Device()
        try:
            self.name = device.name
            with encoder, decoder:
                plan = Plan()
                plan_encoder(plan, encoder)
                plan_heads(plan, encoder)
                plan_decoder(plan, decoder)
                for name, values in tables().items():
                    plan.add(name, values.nbytes, values.tobytes)
                self._load(plan.items)
            self._plan_arena()
            self.host = vk.Buffer(device, 4 * (RESULT_AT + RESULT_SIZE), vk.STORAGE | vk.TRANSFER_SRC | vk.TRANSFER_DST,
                                  vk.HOST_VISIBLE | vk.HOST_COHERENT | vk.HOST_CACHED)
            self.floats = np.frombuffer(self.host.view(), np.float32)
            self.words = np.frombuffer(self.host.view(), np.uint32)
            self.arena = vk.Buffer(device, 8 * self.arena_units, vk.STORAGE | vk.TRANSFER_DST | vk.TRANSFER_SRC,
                                   vk.DEVICE_LOCAL)
            self.program = vk.Program(device, [self.weights, self.arena, self.arena, self.host], 32)
            self.pipelines, self.commands, self.steps = {}, None, {}
            self.frames = [0] * LANES
            self._warm_up()
        except BaseException:
            device.close()
            raise

    def _load(self, plan):
        """Convert one tensor at a time through one small buffer, then free it."""
        device = self.device
        self.offsets, total = {}, 0
        for name, length, _ in plan:
            self.offsets[name] = total
            total += (length + 15) & ~15
        if device.max_range < total:
            raise vk.VulkanError('The GPU cannot address the Cohere weights as one buffer.')
        self.weights = vk.Buffer(device, total, vk.STORAGE | vk.TRANSFER_DST, vk.DEVICE_LOCAL)
        staging = vk.Buffer(device, 4 * CHUNK, vk.TRANSFER_SRC, vk.HOST_VISIBLE | vk.HOST_COHERENT)
        view, commands = staging.view(), device.commands()
        device.end(commands)
        used, start = 0, 0

        def flush():
            nonlocal used, start
            if used:
                device.begin(commands)
                copy = vk.Copy(0, start, used)
                device.lib.vkCmdCopyBuffer(commands, staging.handle, self.weights.handle, vk.u32(1), ctypes.byref(copy))
                device.end(commands)
                device.submit(commands)
                device.wait()
                start, used = start + used, 0

        for name, length, produce in plan:
            values = produce()
            if len(values) != length:
                raise ValueError(f'Unexpected size of {name} in the Cohere model.')
            # The word head (22 MB) is larger than the staging buffer, so copy in pieces.
            done = 0
            while done < length:
                if used == 4 * CHUNK:
                    flush()
                count = min(length - done, 4 * CHUNK - used)
                view[used:used + count] = memoryview(values)[done:done + count]
                used, done = used + count, done + count
            used = min((used + 15) & ~15, 4 * CHUNK)
        flush()
        staging.free()

    def _plan_arena(self):
        """Offsets in fp16 vec4 units (8 bytes). Encoder and timing heads share one scratch area."""
        at = 0

        def take(units):
            nonlocal at
            at += (units + 1) & ~1  # vec4 views need 16-byte alignment
            return at - ((units + 1) & ~1)

        # Encoder layers: residual fp32, a (rows x 768), b (rows x 2304).
        layers = MAX_T * WIDTH // 2 + MAX_T * WIDTH // 4 + MAX_T * 3 * WIDTH // 4
        front = MAX_T * WIDTH // 2                       # the linear projection writes the residual
        self.maps = [front]
        frames = MAX_MEL
        for halve, bands in ((True, 64), (True, 32), (False, 32), (True, 16), (False, 16)):
            frames = (frames + 1) // 2 if halve else frames
            self.maps.append(self.maps[-1] + frames * bands * 64)
        self.permuted = self.maps[-1]
        # Timing heads: projected, x (fp32), norm, unfolded, gate. Word logits are smaller.
        boundary = MAX_T * 64 + MAX_MEL * 128 + MAX_MEL * 64 + MAX_MEL * 320 + MAX_MEL * 64
        scratch = max(layers, self.permuted + MAX_T * 1024, boundary, MAX_T * (ALIGNMENT_PADDED + WIDTH) // 4)
        take(scratch)
        self.residual, self.a, self.b = 0, MAX_T * WIDTH // 2, MAX_T * WIDTH // 2 + MAX_T * WIDTH // 4
        self.inputs = 2 * take(AUDIO // 2 + 1)           # floats
        self.encoded = take(MAX_T * OUTPUT // 4)         # fp16, encoder output
        self.mel = [take(MAX_MEL * 128 // 2) for _ in range(LANES)]
        self.tap_word = [take(MAX_T * WIDTH // 2) for _ in range(LANES)]
        self.tap_boundary = [take(MAX_T * WIDTH // 2) for _ in range(LANES)]
        cross = MAX_T * OUTPUT // 4
        self.cross = [[take(cross * LANES) for _ in 'kv'] for _ in range(DECODER_LAYERS)]
        self.cross_stride = cross
        self.self_stride = MAX_TOKENS * 512 // 4
        self.kv = [[take(self.self_stride * LANES) for _ in 'kv'] for _ in range(DECODER_LAYERS)]
        self.state = take(STATE_SIZE // 2)
        self.x = take(LANES * OUTPUT // 2)               # fp32 residual
        self.norm = take(LANES * OUTPUT // 4)
        self.temp = take(LANES * 3 * OUTPUT // 4)        # q, k, v
        self.attended = take(LANES * OUTPUT // 4)
        self.ff = take(LANES * 3072 // 4)
        self.logits = take(LANES * VOCABULARY // 2)      # fp32
        self.scratch_out = take(MAX_MEL * 2)             # fp32, classifier
        self.arena_units = at

    def _pipeline(self, shader, *constants):
        key = (shader, *constants)
        if key not in self.pipelines:
            self.pipelines[key] = self.program.pipeline((SHADERS / f'{shader}.spv').read_bytes(), constants)
        return self.pipelines[key]

    def w(self, name, unit=16):
        return self.offsets[name] // unit

    def _begin(self, commands):
        self.device.begin(commands)
        self.program.bind(commands)
        self.device.barrier(commands, vk.ANY_WRITE, vk.SHADER)

    def _run(self, commands, shader, groups, push, *constants, barrier=True):
        self.program.dispatch(commands, self._pipeline(shader, *constants), struct.pack(f'{len(push)}I', *push),
                              (*groups, 1, 1)[:3])
        if barrier:
            self.device.barrier(commands)

    def _copy(self, commands, source, target, source_at, target_at, length):
        copy = vk.Copy(source_at, target_at, length)
        self.device.barrier(commands, vk.ANY_WRITE, vk.ANY_ACCESS)
        self.device.lib.vkCmdCopyBuffer(commands, source.handle, target.handle, vk.u32(1), ctypes.byref(copy))
        self.device.barrier(commands, vk.ANY_WRITE, vk.ANY_ACCESS)
        self.device.barrier(commands, vk.ANY_WRITE, vk.SHADER)

    def _dense(self, commands, mode, name, x, y, k, m, rows, barrier=True):
        # Tile heights measured for Voz on RDNA2: tall tiles need enough rows or wide outputs.
        tile = 12 if rows > 376 or m >= 2304 else 8
        bias = self.w(name + '.bias') if mode else 0
        self._run(commands, 'matmul', (-(-m // 256), -(-rows // tile)),
                  (self.w(name, 8), x, y, rows, k, m, bias), tile, mode, barrier=barrier)

    def _quant(self, commands, mode, name, x, y, k, m, rows, bias=None, tile=None, barrier=True):
        tile = tile or (12 if rows > 376 or m >= 2304 else 8)
        self._run(commands, 'matmul4', (-(-m // 256), -(-rows // tile)),
                  (self.w(name), self.w(name + '.scales'), x, y, rows, k, m, self.w(bias) if bias else 0),
                  tile, mode, barrier=barrier)

    # Front end, encoder, and the decoder's cross keys and values ------------------------------

    def _record_encoder(self, commands, samples, lane):
        """Front end, then one command buffer per four layers, then the cross attention inputs."""
        device = self.device
        mel = samples // 160
        frames = [mel]
        for _ in range(3):
            frames.append((frames[-1] + 1) // 2)
        rows = frames[-1]
        used = []

        def start():
            used.append(commands[len(used)])
            self._begin(used[-1])
            return used[-1]

        def norm(name):
            self._run(c, 'rmsnorm', (rows,), (self.residual, self.a, self.w(name)), WIDTH)

        def feed_forward(layer, name):
            prefix = f'{layer}.{name}.'
            norm(f'{layer}.norm_{name}')
            self._quant(c, SILU, prefix + 'gate_proj', self.a, self.b, WIDTH, 2304, rows, prefix + 'gate_proj.bias')
            self._quant(c, GATE, prefix + 'up_proj', self.a, self.b, WIDTH, 2304, rows, prefix + 'up_proj.bias')
            self._quant(c, HALF_RESIDUAL, prefix + 'down_proj', self.b, self.residual, 2304, WIDTH, rows,
                        prefix + 'down_proj.bias')

        def conv2d(name, x, y, count, bands, first=0):
            self._run(c, 'conv2d', (bands // 2, (count + 1) // 2),
                      (x, y, self.w(name, 2), self.w(name + '.bias'), count, bands), first)

        c = start()
        self._copy(c, self.host, self.arena, 0, 4 * self.inputs, 4 * (samples + 512))
        maps, bank = self.maps, self.mel[lane]
        self.program.dispatch(c, self._pipeline('logmel'), struct.pack(
            '4If', self.inputs, bank // 2, self.w('dft'), self.w('filters'), GUARD), (mel, 1, 1))
        device.barrier(c)
        self._run(c, 'mel_norm', (128,), (bank * 2, mel))
        conv2d('conv0', bank * 2, maps[0], mel, 128, 1)
        conv2d('conv2', maps[0], maps[1], frames[1], 64)
        self._dense(c, SILU, 'pw3', maps[1], maps[2], 256, 256, frames[2] * 32)
        conv2d('conv5', maps[2], maps[3], frames[2], 32)
        self._dense(c, SILU, 'pw6', maps[3], maps[4], 256, 256, rows * 16)
        self._run(c, 'permute', (rows,), (maps[4] * 4, self.permuted))
        self._quant(c, START_RESIDUAL, 'linear', self.permuted, self.residual, 4096, WIDTH, rows, 'linear.bias')

        q, k, v = (self.b + rows * WIDTH // 4 * n for n in range(3))
        for layer in range(LAYERS):
            if layer % 4 == 0:
                c = start()
            # The timing heads read the input of layers 9 and 19.
            if layer in (9, 19):
                tap = self.tap_word if layer == 9 else self.tap_boundary
                self._copy(c, self.arena, self.arena, 8 * self.residual, 8 * tap[lane], 4 * rows * WIDTH)
            feed_forward(layer, 'feed_forward1')
            norm(f'{layer}.norm_self_att')
            for name, target in zip(('q_proj', 'k_proj', 'v_proj'), (q, k, v)):
                self._quant(c, PLAIN, f'{layer}.{name}', self.a, target, WIDTH, WIDTH, rows, barrier=name == 'v_proj')
            for name, target in (('q_norm', q), ('k_norm', k)):
                self._run(c, 'qk_rope', (rows, HEADS), (target, self.w(f'{layer}.{name}'), self.w('cos'), self.w('sin')),
                          barrier=name == 'k_norm')
            self._run(c, 'attention', (rows, HEADS), (q, k, v, self.a, rows))
            self._quant(c, RESIDUAL, f'{layer}.o_proj', self.a, self.residual, WIDTH, WIDTH, rows, f'{layer}.o_proj.bias')
            norm(f'{layer}.norm_conv')
            self._dense(c, PLAIN_BIAS, f'{layer}.pointwise_conv1', self.a, self.b, WIDTH, 2 * WIDTH, rows)
            self._run(c, 'glu_conv', (3, rows), (self.b, self.a, self.w(f'{layer}.depthwise', 2),
                                                 self.w(f'{layer}.depthwise.bias'), rows))
            self._dense(c, RESIDUAL, f'{layer}.pointwise_conv2', self.a, self.residual, WIDTH, WIDTH, rows)
            feed_forward(layer, 'feed_forward2')

        c = start()
        norm('out_norm')
        self._quant(c, PLAIN, 'projection', self.a, self.encoded, WIDTH, OUTPUT, rows)
        for layer in range(DECODER_LAYERS):
            keys, values = (area + lane * self.cross_stride for area in self.cross[layer])
            self._quant(c, PLAIN, f'd{layer}.cross.k_proj', self.encoded, keys, OUTPUT, OUTPUT, rows)
            self._quant(c, PLAIN, f'd{layer}.cross.v_proj', self.encoded, values, OUTPUT, OUTPUT, rows)
            self._run(c, 'dec_qk', (rows, 8), (keys, keys, self.w(f'd{layer}.cross.k_norm'), 0, 0, 0, 0), 2)
        for buffer in used:
            device.end(buffer)
        return used, rows

    def encode(self, audio, lane=0):
        """Encode pre-emphasized samples (at most 35 s) into a decoder lane; returns its frames."""
        samples = len(audio)
        if not 160 <= samples <= MAX_SAMPLES:
            raise ValueError('Cohere encodes 10 ms to 35 s of audio at a time.')
        if self.commands is None:
            self.commands = [self.device.commands() for _ in range(2 + LAYERS // 4)]
            for buffer in self.commands:
                self.device.end(buffer)
        used, rows = self._record_encoder(self.commands, samples, lane)
        self.floats[:256] = 0
        self.floats[256:256 + samples] = audio
        self.floats[256 + samples:512 + samples] = 0
        self.device.submit(*used)
        self.device.wait()
        self.frames[lane] = samples
        return rows

    # Decoder ----------------------------------------------------------------------------------

    def _record_step(self, c, lanes, prompt):
        base = self.state * 2  # uint offset
        tokens = base + 4 + LANES
        x, norm, temp, attended = self.x, self.norm, self.temp, self.attended
        q, k, v = (temp + lanes * OUTPUT // 4 * n for n in range(3))

        def rms(name):
            self._run(c, 'rmsnorm', (lanes,), (x // 2, norm, self.w(name)), OUTPUT)

        def quant(mode, name, source, target, inputs, outputs):
            # Every mode that adds a bias adds zero: the decoder has none.
            self._quant(c, mode, name, source, target, inputs, outputs, lanes,
                        'zero' if mode not in (PLAIN, RESULT) else None, tile=lanes)

        def qk(mode, source, target, weight, heads):
            self._run(c, 'dec_qk', (lanes, heads), (source, target, weight, self.w('decoder.cos'),
                                                    self.w('decoder.sin'), base, self.self_stride), mode)

        self._run(c, 'dec_embed', (lanes,), (self.w('embedding', 8), x // 2, base, tokens))
        for layer in range(DECODER_LAYERS):
            name = f'd{layer}.'
            rms(name + 'input_layernorm')
            quant(PLAIN, name + 'self.q_proj', norm, q, OUTPUT, OUTPUT)
            quant(PLAIN, name + 'self.k_proj', norm, k, OUTPUT, 512)
            quant(PLAIN, name + 'self.v_proj', norm, v, OUTPUT, 512)
            qk(3, q, q, self.w(name + 'self.q_norm'), 8)
            qk(0, k, self.kv[layer][0], self.w(name + 'self.k_norm'), 4)
            qk(1, v, self.kv[layer][1], 0, 4)
            self._run(c, 'dec_attention', (lanes, 8), (q, *self.kv[layer], attended, base, self.self_stride), 1)
            quant(RESIDUAL, name + 'self.o_proj', attended, x // 2, OUTPUT, OUTPUT)
            rms(name + 'post_attention_layernorm')
            quant(PLAIN, name + 'cross.q_proj', norm, q, OUTPUT, OUTPUT)
            qk(2, q, q, self.w(name + 'cross.q_norm'), 8)
            self._run(c, 'dec_attention', (lanes, 8), (q, *self.cross[layer], attended, base, self.cross_stride), 0)
            quant(RESIDUAL, name + 'cross.o_proj', attended, x // 2, OUTPUT, OUTPUT)
            rms(name + 'final_layernorm')
            quant(SILU, name + 'gate_proj', norm, self.ff, OUTPUT, 3072)
            quant(GATE, name + 'up_proj', norm, self.ff, OUTPUT, 3072)
            quant(RESIDUAL, name + 'down_proj', self.ff, x // 2, 3072, OUTPUT)
        rms('norm')
        quant(START_RESIDUAL, 'lm_head', norm, self.logits // 2, OUTPUT, VOCABULARY)
        self._run(c, 'argmax', (lanes,), (self.logits // 2, base, tokens), prompt)
        self._run(c, 'tick', (1,), (base,))

    def _steps(self, lanes, prompt):
        """A command buffer of STEPS decoder steps; the step number lives on the GPU."""
        if (lanes, prompt) not in self.steps:
            commands = self.device.commands()
            self.program.bind(commands)
            self.device.barrier(commands, vk.ANY_WRITE, vk.SHADER)
            for _ in range(STEPS):
                self._record_step(commands, lanes, prompt)
            self.device.barrier(commands, vk.SHADER, vk.ANY_WRITE)
            self._copy(commands, self.arena, self.host, 8 * self.state, 4 * STATE, 4 * STATE_SIZE)
            self.device.barrier(commands, vk.ANY_WRITE, vk.HOST_READ)
            self.device.end(commands)
            self.steps[lanes, prompt] = commands
        return self.steps[lanes, prompt]

    def decode(self, lanes, prompt, end, cancelled=lambda: None):
        """Greedy tokens of the first ``lanes`` encoded lanes, without the prompt and ``end``."""
        state = self.words[STATE:STATE + STATE_SIZE]
        state[:] = 0
        for lane in range(lanes):
            state[4 + lane] = (((self.frames[lane] // 160 + 1) // 2 + 1) // 2 + 1) // 2
        tokens = state[4 + LANES:].reshape(MAX_TOKENS, LANES)
        tokens[:len(prompt)] = np.array(prompt)[:, None]
        steps = self._steps(lanes, len(prompt))
        upload = self.device.commands()
        self._copy(upload, self.host, self.arena, 4 * STATE, 8 * self.state, 4 * STATE_SIZE)
        self.device.end(upload)
        self.device.submit(upload)
        self.device.wait()
        self.device.call('vkFreeCommandBuffers', self.device.pool, vk.u32(1), ctypes.byref(upload))
        done = 0
        while done < MAX_TOKENS - 1:
            cancelled()
            self.device.submit(steps)
            self.device.wait()
            done += STEPS
            generated = tokens[len(prompt):min(done + 1, MAX_TOKENS), :lanes]
            if (generated == end).any(axis=0).all():
                break
        generated = tokens[len(prompt):min(done + 1, MAX_TOKENS), :lanes]
        result = []
        for lane in range(lanes):
            column = generated[:, lane].tolist()
            result.append(column[:column.index(end)] if end in column else column)
        return result

    # Word timing heads ------------------------------------------------------------------------

    def _once(self, record):
        commands = self.device.commands()
        self.program.bind(commands)
        self.device.barrier(commands, vk.ANY_WRITE, vk.SHADER)
        record(commands)
        self.device.barrier(commands, vk.ANY_WRITE, vk.HOST_READ)
        self.device.end(commands)
        self.device.submit(commands)
        self.device.wait()
        self.device.call('vkFreeCommandBuffers', self.device.pool, vk.u32(1), ctypes.byref(commands))

    def _rows(self, lane):
        return (((self.frames[lane] // 160 + 1) // 2 + 1) // 2 + 1) // 2

    def emissions(self, lane, classes):
        """log_softmax [frames, len(classes)] of the word timestamp head for one encoded lane."""
        if len(classes) > MAX_LABELS:
            raise ValueError('Too many distinct characters to align.')
        rows, stride = self._rows(lane), ALIGNMENT_PADDED // 4
        self.words[LABELS:LABELS + len(classes)] = classes

        def record(c):
            self._dense(c, PLAIN_BIAS, 'word', self.tap_word_input(c, lane), 0, WIDTH, ALIGNMENT_PADDED, rows)
            self._run(c, 'emissions', (rows,), (0, stride, LABELS, RESULT_AT, len(classes)))

        self._once(record)
        return self.floats[RESULT_AT:RESULT_AT + rows * len(classes)].reshape(rows, len(classes)).copy()

    def tap_word_input(self, c, lane):
        """The stored fp32 layer output as fp16, in the space after the word logits."""
        rows = self._rows(lane)
        target = MAX_T * ALIGNMENT_PADDED // 4
        self._run(c, 'narrow', (rows,), (self.tap_word[lane] // 2, target, WIDTH // 4))
        return target

    def boundaries(self, lane):
        """Word start and end logits [mel frames, 2] for one encoded lane."""
        rows, mel = self._rows(lane), self.frames[lane] // 160
        projected = 0
        x = projected + MAX_T * 64
        normed = x + MAX_MEL * 128
        unfolded = normed + MAX_MEL * 64
        gate = unfolded + MAX_MEL * 320

        def record(c):
            narrowed = gate  # free until the first block
            self._run(c, 'narrow', (rows,), (self.tap_boundary[lane] // 2, narrowed, WIDTH // 4))
            self._quant(c, PLAIN_BIAS, 'boundary.projection', narrowed, projected, WIDTH, SUB, rows,
                        'boundary.projection.bias')
            self._run(c, 'bound_in', (mel,), (self.mel[lane] * 2, projected, x // 2, self.w('boundary.mel'),
                                             self.w('boundary.mel.bias'), self.w('boundary.sub'), mel))
            for block in range(BLOCKS):
                name = f'boundary.{block}.'
                for stage in 0, 1:  # reduce every channel, then normalize over all of them
                    self._run(c, 'inorm', (SUB,), (x * 2, normed * 4, self.w(name + 'scale'), self.w(name + 'shift'), mel,
                                                   unfolded * 2, stage))
                self._run(c, 'unfold', (mel,), (normed, unfolded, mel, 1 << block))
                self._dense(c, GELU, name + 'conv', unfolded, gate, 5 * SUB, SUB, mel)
                self._dense(c, RESIDUAL, name + 'pointwise', gate, x // 2, SUB, SUB, mel)
            self._run(c, 'narrow', (mel,), (x // 2, unfolded, SUB // 4))
            self._dense(c, PLAIN_BIAS, 'boundary.classifier', unfolded, gate, SUB, 4, mel)
            self._copy(c, self.arena, self.host, 8 * gate, 4 * RESULT_AT, 8 * mel)

        self._once(record)
        half = np.frombuffer(self.host.view(), np.float16, mel * 4, 4 * RESULT_AT).reshape(mel, 4)
        return half[:, :2].astype(np.float32)

    # Tests ------------------------------------------------------------------------------------

    def run(self, audio):
        """Encoder output [1, frames, 1024] of pre-emphasized samples, for comparison with ONNX."""
        rows = self.encode(audio)
        self._once(lambda c: self._copy(c, self.arena, self.host, 8 * self.encoded, 4 * RESULT_AT, 2 * rows * OUTPUT))
        half = np.frombuffer(self.host.view(), np.float16, rows * OUTPUT, 4 * RESULT_AT)
        return half.astype(np.float32).reshape(1, rows, OUTPUT)

    def _warm_up(self):
        """Compile every pipeline now, so the first recording does not wait for it."""
        for samples in (16_000, MAX_SAMPLES):
            for lane in range(LANES):
                self.encode(np.zeros(samples, np.float32), lane)
        for lanes in range(1, LANES + 1):
            self._steps(lanes, 6)
        self.emissions(0, [0])
        self.boundaries(0)

    def close(self):
        self.device.close()
