// Shared buffer views. Offsets count elements of the view they index.
#extension GL_EXT_shader_explicit_arithmetic_types_float16 : require
#extension GL_EXT_shader_16bit_storage : require
#extension GL_EXT_control_flow_attributes : require
const uint T = 188, MEL_T = 1500, MELS = 128, BINS = 257, HOP = 160;
layout(set = 0, binding = 0) restrict readonly buffer Weights1 { float16_t w1[]; };
layout(set = 0, binding = 0) restrict readonly buffer Weights4 { f16vec4 w4[]; };
// Binding 1 and 2 are the same arena. In-place shaders use binding 2 for both directions.
layout(set = 0, binding = 1) readonly buffer In4 { f16vec4 x4[]; };
layout(set = 0, binding = 1) readonly buffer InF { float xf[]; };
layout(set = 0, binding = 2) buffer Out4 { f16vec4 y4[]; };
layout(set = 0, binding = 2) buffer OutF { float yf[]; };
layout(set = 0, binding = 2) buffer OutF4 { vec4 yf4[]; };
layout(set = 0, binding = 3) buffer Host { float host[]; };
layout(set = 0, binding = 3) buffer Host4 { vec4 host4[]; };
