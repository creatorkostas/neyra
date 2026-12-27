// Shared buffer views. Offsets count elements of the view they index.
#extension GL_EXT_shader_explicit_arithmetic_types_float16 : require
#extension GL_EXT_shader_16bit_storage : require
#extension GL_EXT_control_flow_attributes : require
const uint MELS = 128, WIDTH = 768;
layout(set = 0, binding = 0) restrict readonly buffer Weights1 { float16_t w1[]; };
layout(set = 0, binding = 0) restrict readonly buffer Weights4 { f16vec4 w4[]; };
layout(set = 0, binding = 0) restrict readonly buffer WeightsF { vec4 wf4[]; };
layout(set = 0, binding = 0) restrict readonly buffer WeightsQ { uvec4 wq[]; };
// Binding 1 and 2 are the same arena. In-place shaders use binding 2 for both directions.
layout(set = 0, binding = 1) readonly buffer In1 { float16_t x1[]; };
layout(set = 0, binding = 1) readonly buffer In4 { f16vec4 x4[]; };
layout(set = 0, binding = 1) readonly buffer InF { float xf[]; };
layout(set = 0, binding = 2) buffer Out4 { f16vec4 y4[]; };
layout(set = 0, binding = 2) buffer OutF { float yf[]; };
layout(set = 0, binding = 2) buffer OutF4 { vec4 yf4[]; };
layout(set = 0, binding = 3) buffer Host4 { vec4 host4[]; };
layout(set = 0, binding = 2) buffer OutU { uint u[]; };
layout(set = 0, binding = 2) buffer Out1 { float16_t y1[]; };
layout(set = 0, binding = 3) buffer HostF { float hf[]; };
layout(set = 0, binding = 3) buffer HostU { uint hu[]; };
// Decoder state at the uint offset "state": the step, then the encoder frames of each lane at state + 4.
const uint LANES = 4;
