// What a matrix product does with its four outputs, chosen by MODE.
// Abramowitz and Stegun 7.1.26, within 1.5e-7.
vec4 erf4(vec4 x) {
    vec4 t = 1 / (1 + 0.3275911 * abs(x));
    vec4 p = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
    return sign(x) * (1 - p * exp(-x * x));
}
void emit(uint mode, uint to, uint bias, vec4 v) {
    if (mode == 0) { y4[to] = f16vec4(v); return; }                  // plain
    if (mode == 6) { host4[to] = v; return; }                        // result
    v += wf4[bias];
    if (mode == 1) y4[to] = f16vec4(v / (1 + exp(-v)));              // SiLU
    else if (mode == 2) y4[to] = f16vec4(vec4(y4[to]) * v);          // gate
    else if (mode == 3) yf4[to] += v;                                // residual
    else if (mode == 4) yf4[to] += 0.5 * v;                          // half residual
    else if (mode == 5) yf4[to] = v;                                 // start residual
    else if (mode == 8) y4[to] = f16vec4(v * 0.5 * (1 + erf4(v * 0.7071067811865475)));  // GELU
    else y4[to] = f16vec4(v);                                        // bias only
}
