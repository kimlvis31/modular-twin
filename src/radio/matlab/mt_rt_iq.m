function [rx,tx,fs,bank] = mt_rt_iq(channel,seed,rows,links,impulse)
% Absolute delays and complex baseband path coefficients, one row per ray.
% Reference TX has unit mean power. Columns represent independent receivers.
persistent last frame rate
if isempty(last) || ~isequal(last,[channel seed])
    old = rng;
    restore = onCleanup(@() rng(old));
    rng(seed,"twister");
    cfg = lrwpanHRPConfig(Mode="BPRF",Channel=channel,CodeIndex=9, ...
        PreambleDuration=64,STSPacketConfiguration=0,PSDULength=32,Ranging=true);
    bits = crcGenerate(randi([0 1],240,1),crcConfig(Polynomial=[16 12 5 0]));
    x = lrwpanWaveformGenerator(bits,cfg);
    frame = x/sqrt(mean(abs(x).^2));
    rate = cfg.SampleRate;
    last = [channel seed];
end
tx = frame;
if impulse, tx = 1; end
fs = rate;
filters = cell(1,links);
for index=1:links
    data = rows(rows(:,1)==index,2:4);
    if isempty(data)
        filters{index} = 0;
        continue
    end
    % Combine coincident delays coherently. MATLAB provides the fractional taps.
    [d,~,ix] = unique(data(:,1));
    gains = accumarray(ix,complex(data(:,2),data(:,3)));
    assert(all(d>=0 & d<1e-4),"Unsupported absolute delay");
    filter = comm.ChannelFilter(SampleRate=fs,PathDelays=d.',NormalizeChannelOutputs=false);
    meta = info(filter);
    taps = gains.' * meta.ChannelFilterCoefficients;
    filters{index} = taps(1+meta.ChannelFilterDelay:end);
end
bank = complex(zeros(max(cellfun(@numel,filters)),links));
for index=1:links
    bank(1:numel(filters{index}),index) = filters{index}(:);
end
if impulse
    rx = bank;
elseif size(bank,1)==1
    % fftfilt interprets a single row as one long filter, not independent links.
    rx = tx*bank;
else
    padded = [tx;zeros(size(bank,1)-1,1)];
    rx = fftfilt(bank,padded);
end
end
