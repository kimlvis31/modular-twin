function [wave,bits] = mt_dwm_frame(seed,address,cfg,crc,inject)
rng(seed,"twister");
% Synthetic link identifier is known to the receiver. No payload oracle.
header = double(bitget(uint32(address),32:-1:1).');
bits = crcGenerate([header;randi([0 1],208,1)],crc);
if inject, bits(end) = 1-bits(end); end
wave = lrwpanWaveformGenerator(bits,cfg);
end
