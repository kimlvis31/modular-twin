function [rx,h] = mt_band_rx(wave,rays,fs)
% Rows are [absolute delay, real gain, imaginary gain, zero-based band, count].
% A single-frequency run retains the original fractional-delay filter.
if isvector(rays), rays = reshape(rays,1,[]); end
if isempty(rays) || size(rays,2)==3
    [rx,h] = mt_event_rx(wave,rays,fs);
    return
end
assert(size(rays,2)==5,"Invalid sub-band path format");
B = 499.2e6;
nfft = 8192;
n = rays(1,5);
assert(n==fix(n) && n>=2 && n<=nfft*B/fs && all(rays(:,5)==n),"Invalid sub-band count");
assert(all(rays(:,4)>=0 & rays(:,4)<n & rays(:,4)==fix(rays(:,4))),"Invalid band index");
% Half-open frequency slices, extending the two edge filters outside the
% nominal RF bandwidth so the oversampled pulse has no artificial hard cutoff.
persistent lastGrid owner
if ~isequal(lastGrid,[fs B nfft n])
    f = (-nfft/2:nfft/2-1).' * (fs/nfft);
    owner = max(0,min(n-1,floor((f/B+0.5)*n)));
    lastGrid = [fs B nfft n];
end
H = complex(zeros(nfft,1));
bank = [];
for i = unique(rays(:,4)).'
    part = rays(rays(:,4)==i,1:3);
    offset = B*(2*i+1-n)/(2*n);
    % Sionna supplied exp(-j*2*pi*(fc+offset)*tau). Convert to fc before
    % applying the absolute fractional delay at baseband frequency f.
    gain = complex(part(:,2),part(:,3)).*exp(2i*pi*offset*part(:,1));
    [~,taps,bank] = mt_event_rx([],[part(:,1),real(gain),imag(gain)],fs,bank);
    assert(numel(taps)<=nfft/2,"RT impulse response exceeds receiver window");
    response = fftshift(fft(taps,nfft));
    mask = owner==i;
    H(mask) = response(mask);
end
% Empty bands remain zero. Retain the causal half for linear convolution.
impulse = ifft(ifftshift(H));
h = impulse(1:nfft/2);
rx = fftfilt(h,[wave;zeros(numel(h)-1,1)]);
end
