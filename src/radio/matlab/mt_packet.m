function result = mt_packet(distance, channel, receiver, settings)
% One HPRF PDU. Only the known synchronization header is used for acquisition.
o = jsondecode(settings);
persistent cfg fs crc ref air
if isempty(cfg)
    cfg = lrwpanHRPConfig(Mode="HPRF",PSDULength=32);
    fs = cfg.SampleRate;
    crc = crcConfig(Polynomial=[16 12 5 0]);
    fields = lrwpanHRPFieldIndices(cfg);
    template = lrwpanWaveformGenerator(zeros(256,1),cfg);
    ref = template(1:fields.SHR(2));
    air = ceil(numel(template)*1e9/fs);
end
rng(o.payload_seed,"twister");
bits = crcGenerate(randi([0 1],240,1),crc);
if isfield(o,"inject_bad_crc") && o.inject_bad_crc
    bits(end) = 1-bits(end);
end
wave = lrwpanWaveformGenerator(bits,cfg);
n = numel(wave);
d = distance*fs/299792458;
group = 0;
rng(o.block_seed,"twister");
if strcmp(o.mode,"ray")
    rx = zeros(n+ceil(d)+4096,1);
    rx(round(d)+(1:n)) = o.direct*wave;
    for j=1:numel(o.paths)
        ray = o.paths(j);
        lag = ray.length_m*fs/299792458;
        f = lag-floor(lag);
        ix = floor(lag)+(1:n);
        rx(ix) = rx(ix)+(1-f)*ray.gain*wave;
        rx(ix+1) = rx(ix+1)+f*ray.gain*wave;
    end
else
    h = uwbChannel(Environment="Industrial",HasLOS=strcmp(channel,"los"), ...
        Distance=distance,SampleRate=fs,RandomStream="Global stream");
    rx = h([zeros(round(d),1);wave;zeros(4096,1)]);
    meta = info(h);
    group = sum([meta.FrequencyFilterDelay,meta.ChannelFilterDelay]);
end
r = struct("status","no_signal","air_ns",air,"samples",n,"score",0);
if norm(rx)>0
    rng(o.noise_seed,"twister");
    sigma = sqrt(sum(abs(rx).^2)/n * 10^(-o.snr_db/10)/2);
    rx = rx + sigma*(randn(size(rx))+1i*randn(size(rx)));
    m = numel(ref);
    matches = conv(rx(1:m+numel(rx)-n),flipud(conj(ref)),"valid");
    amp = abs(matches);
    amp(1:group) = 0;
    [v,peak] = max(amp);
    r.score = v/max(eps,norm(rx(peak:peak+m-1))*norm(ref));
    r.status = "sync";
    if r.score >= o.sync_min
        first = peak;
        if ~strcmp(receiver,"peak")
            cut = v*o.threshold;
            if strcmp(receiver,"adaptive")
                floorLevel = median(amp);
                cut = max(cut,floorLevel+8*median(abs(amp-floorLevel)));
            end
            idx = (group+1:peak-1)';
            hit = find(amp(idx)>=cut & amp(idx)>amp(max(1,idx-1)) & amp(idx)>=amp(idx+1),1);
            if ~isempty(hit)
                first = idx(hit);
            end
        end
        segment = real(rx(peak-1+(1:n))*exp(-1i*angle(matches(peak))));
        segment = segment * (norm(ref)/max(eps,norm(segment(1:m))));
        r.status = "decode";
        payload = lrwpanWaveformDecoder(segment,cfg);
        if numel(payload)==256
            [~,bad] = crcDetect(double(payload(:)),crc);
            r.status = "crc";
            if ~bad
                r.status = "ok";
                r.tof_ns = (first-1-group)*1e9/fs;
            end
        end
    end
end
result = jsonencode(r);
end
