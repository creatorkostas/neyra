// Negative handles encode the word address of a packed tensor's header.
// Values are unpacked only into registers or the current workgroup tile.
float loadWeight(int handle, int index) {
    if(handle>=0) return w[handle+index];
    int base=-handle-2;
    int bits=floatBitsToInt(w[base]);
    int group=floatBitsToInt(w[base+1]);
    uint descriptor=floatBitsToUint(w[base+2]);
    int scales=base+3+int(descriptor&0x7fffffffu);
    int slot=index/group;
    float scale;
    if((descriptor>>31)!=0u)
        scale=unpackHalf2x16(floatBitsToUint(w[scales+slot/2]))[slot%2];
    else
        scale=w[scales+slot];
    if(bits==4) {
        uint word=floatBitsToUint(w[base+3+index/8]);
        return float(int(bitfieldExtract(word,4*(index%8),4))-8)*scale;
    }
    int word=floatBitsToInt(w[base+3+index/4]);
    return float(bitfieldExtract(word,8*(index%4),8))*scale;
}
