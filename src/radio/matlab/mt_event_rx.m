function [rx,h,bank] = mt_event_rx(wave,rays,fs,bank)
% Apply absolute RT baseband gains to this packet, including fractional delays.
% Each row contains [delay_s, real_gain, imag_gain] at its own TX instant.
if nargin<4, bank = []; end
if isempty(rays)
    h = 0;
    rx = zeros(numel(wave),1);
    return
end
rays = reshape(rays,[],3);
[d,~,idx] = unique(rays(:,1));
g = accumarray(idx,complex(rays(:,2),rays(:,3)));
% Cache only immutable coefficients within this packet. No filter state or
% gains cross bands, and even a single different delay requires a new bank.
if isempty(bank) || bank.fs~=fs || ~isequal(bank.delays,d)
    filter = comm.ChannelFilter(SampleRate=fs,PathDelays=d.',NormalizeChannelOutputs=false);
    bank = struct("fs",fs,"delays",d,"meta",info(filter));
end
meta = bank.meta;
h = g.' * meta.ChannelFilterCoefficients;
h = h(1+meta.ChannelFilterDelay:end).';
if isempty(wave)
    rx = []; % Sub-band assembly needs only the impulse response.
elseif numel(h)==1
    rx = wave*h;
else
    rx = fftfilt(h,[wave;zeros(numel(h)-1,1)]);
end
end
