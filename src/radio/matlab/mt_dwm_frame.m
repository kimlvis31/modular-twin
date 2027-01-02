function [wave,bits] = mt_dwm_frame(seed,address,cfg,crc,inject,payload)
if nargin==6
    assert(numel(payload)==60);
    bytes = hex2dec(reshape(char(payload),2,[]).');
    % Only the byte representation is shared, never waveform or CRC state.
    persistent octets
    if isempty(octets), octets = (dec2bin(0:255,8)-'0').'; end
    bits = crcGenerate(reshape(octets(:,bytes+1),[],1),crc);
else
    % Compatibility with saved synthetic packet captures.
    rng(seed,"twister");
    header = double(bitget(uint32(address),32:-1:1).');
    bits = crcGenerate([header;randi([0 1],208,1)],crc);
end
if inject, bits(end) = 1-bits(end); end
wave = lrwpanWaveformGenerator(bits,cfg);
end
