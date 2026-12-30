function result = mt_range(a, b, channel, seed, receiver)
% One symmetric, quasi-static DS-TWR exchange. Times below are in ns.
c = 299792458;
d = norm(a - b);
tof = d * 1e9 / c;
samples = 0;
air = 0;
if ~strcmp(channel, 'ideal')
    assert(ismember(string(channel), ["los", "nlos"]) && d > 0);
    persistent packet fs
    if isempty(packet)
        rng(7, "twister");
        cfg = lrwpanHRPConfig(Mode="HPRF", PSDULength=32);
        fs = cfg.SampleRate;
        packet = lrwpanWaveformGenerator(mod((1:256)', 2), cfg);
    end
    rng(seed, "twister");
    h = uwbChannel(Environment="Industrial", HasLOS=strcmp(channel,"los"), ...
        Distance=d, SampleRate=fs, RandomStream="Global stream");
    % Apply geometric propagation separately from excess multipath.
    shift = round(tof * fs / 1e9);
    rx = h([zeros(shift,1); packet; zeros(2048,1)]);
    assert(all(isfinite(rx)) && norm(rx)>0);
    meta = info(h);
    group = sum([meta.FrequencyFilterDelay, meta.ChannelFilterDelay]);
    [r, lag] = xcorr(rx, packet);
    amplitude = abs(r);
    [strongest, peak] = max(amplitude);
    if strcmp(receiver, "early")
        % First significant local maximum, using only receiver-side data.
        candidates = find(lag >= group & lag <= lag(peak));
        candidates = candidates(candidates > 1 & candidates < numel(r));
        middle = amplitude(candidates);
        hit = find(middle >= .2*strongest & middle > amplitude(candidates-1) ...
            & middle >= amplitude(candidates+1), 1);
        if ~isempty(hit)
            peak = candidates(hit);
        end
    end
    tof = max(0, lag(peak) - group) * 1e9 / fs;
    samples = numel(packet);
    air = ceil(samples * 1e9 / fs);
end
% One propagation estimate for all three legs. Delays include frame airtime.
db = 100000 + air;
da = 150000 + air;
pollRx = tof;
responseTx = pollRx + db;
responseRx = responseTx + tof;
finalTx = responseRx + da;
finalRx = finalTx + tof;
ra = responseRx;
rb = finalRx - responseTx;
estimated = (ra * rb - da * db) / (ra + rb + da + db);
result = [estimated*c/1e9, ceil(finalRx + air), samples, 3*air, estimated];
end
