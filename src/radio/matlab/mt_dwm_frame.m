function [wave,bits] = mt_dwm_frame(seed,address,cfg,crc,inject,payload)
if nargin==6
    assert(numel(payload)==60);
    bytes = hex2dec(reshape(char(payload),2,[]).');
    bits = crcGenerate(reshape((dec2bin(bytes,8)-'0').',[],1),crc);
else
    % Compatibility with saved synthetic packet captures.
    rng(seed,"twister");
    header = double(bitget(uint32(address),32:-1:1).');
    bits = crcGenerate([header;randi([0 1],208,1)],crc);
end
if inject, bits(end) = 1-bits(end); end
wave = lrwpanWaveformGenerator(bits,cfg);
end
