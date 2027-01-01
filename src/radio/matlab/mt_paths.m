function [y,h] = mt_paths(x, distance, direct, paths, fs, fc)
% Causal propagation with a two-sided, windowed-sinc delay kernel.
% The leading 12 padding samples are removed after filtering.
c = 299792458;
lengths = distance;
gains = direct;
for j=1:numel(paths)
    lengths(end+1) = paths(j).length_m;
    gains(end+1) = paths(j).gain;
    if isfield(paths(j),"phase_rad") && ~isempty(paths(j).phase_rad)
        gains(end) = gains(end)*exp(1i*paths(j).phase_rad);
    end
end
delays = lengths*fs/c;
assert(all(delays>=0 & delays<4096),"Path outside supported 2 us delay span");
k = (-12:12)';
h = complex(zeros(25+ceil(max(delays)),1));
for j=1:numel(delays)
    base = round(delays(j));
    delta = k-(delays(j)-base);
    kernel = sinc(delta).*(.5+.5*cos(pi*delta/13));
    coeff = gains(j)*exp(-2i*pi*fc*lengths(j)/c);
    ix = base+13+k;
    h(ix) = h(ix)+coeff*kernel/sum(kernel);
end
% Preserve the complete impulse response and absolute delay. Convolve only
% the support of the interpolation kernels, then place it on the original clock.
first = min(round(delays))+1;
last = max(round(delays))+25;
v = conv(x,h(first:last));
y = zeros(numel(x)+numel(h)-13,1,'like',v);
skip = max(0,13-first);
offset = max(0,first-13);
y(offset+1:offset+numel(v)-skip) = v(1+skip:end);
end
