function [rows,width] = mt_dwm_group(jobs,options,receiver)
% A group shares a channel and preamble, never a packet clock or RNG state.
o = options{1};
persistent cfg fs ref air n current crc
if isempty(cfg) || current~=o.channel_number
    cfg = lrwpanHRPConfig(Mode="BPRF",Channel=o.channel_number,CodeIndex=9, ...
        PreambleDuration=64,STSPacketConfiguration=0,PSDULength=32,Ranging=true);
    fs = cfg.SampleRate;
    template = lrwpanWaveformGenerator(zeros(256,1),cfg);
    fields = lrwpanHRPFieldIndices(cfg);
    ref = template(1:fields.SHR(2));
    n = numel(template);
    air = ceil(n*1e9/fs);
    crc = crcConfig(Polynomial=[16 12 5 0]);
    current = o.channel_number;
end
fc = 6489.6e6;
if current==9, fc = 7987.2e6; end
count = numel(jobs);
signals = cell(count,1);
payloads = cell(count,1);
groups = zeros(count,1);
costs = cell(count,1);
captures = cell(count,1);
for i=1:count
    o = options{i};
    if ~isfield(o,"address"), o.address = 1; end
    options{i} = o;
    [signals{i},payloads{i},groups(i),costs{i},captures{i}] = receive(jobs(i).distance,jobs(i).model,o,cfg,crc,n,fs,fc);
end

% Ray responses have fixed length. Exclude absent signals without changing order.
width = 0;
correlations = cell(count,1);
live = find(~cellfun(@isempty,signals));
if numel(live)>1
    width = numel(live);
    window = numel(ref)+4096;
    x = complex(zeros(window,width));
    for i=1:width
        x(:,i) = signals{live(i)}(1:window);
    end
    values = mt_gpu_corr(x,ref,4097);
    for i=1:width
        correlations{live(i)} = values(:,i);
    end
end
rows = cell(count,1);
for i=1:count
    decoderStart = tic;
    if isempty(signals{i})
        r = struct("status","no_signal","score",0);
    else
        [r,detail] = decode(signals{i},payloads{i},groups(i),options{i},receiver,ref,n,fs,cfg,crc,correlations{i});
    end
    if strcmp(options{i}.mode,"sionna")
        r.mt_cost = costs{i};
        r.mt_cost.decode_s = toc(decoderStart);
        if ~isempty(signals{i})
            r.mt_cost.recover_s = detail.recover_s;
            r.mt_cost.payload_s = detail.payload_s;
            r.mt_cost.crc_s = detail.crc_s;
        end
    end
    if ~isempty(captures{i}), r.iq = captures{i}; end
    r.air_ns = air;
    r.samples = n;
    rows{i} = jsonencode(r);
end
end

function data = packIQ(x)
pairs = [real(x(:)).';imag(x(:)).'];
data = matlab.net.base64encode(typecast(pairs(:),"uint8"));
end

function [rx,bits,group,cost,capture] = receive(distance,channel,o,cfg,crc,n,fs,fc)
capture = [];
waveStart = tic;
bad = isfield(o,"inject_bad_crc") && o.inject_bad_crc;
if isfield(o,"payload")
    [wave,bits] = mt_dwm_frame(o.payload_seed,o.address,cfg,crc,bad,o.payload);
else
    [wave,bits] = mt_dwm_frame(o.payload_seed,o.address,cfg,crc,bad);
end
cost = struct("tx_s",toc(waveStart));
group = 0;
if strcmp(o.mode,"sionna")
    channelStart = tic;
    % The noise floor is relative to the transmitted reference, never to a
    % normalized received waveform. Do not reapply spreading or carrier phase.
    [rx,h] = mt_band_rx(wave,o.rays,fs);
    cost.filter_s = toc(channelStart);
    assert(numel(rx)<=n+4096,"RT impulse response exceeds receiver window");
    rx = [rx; zeros(n+4096-numel(rx),1)];
    for j=1:numel(o.interferers)
        z = o.interferers(j);
        if isfield(z,"payload")
            w = mt_dwm_frame(z.seed,z.address,cfg,crc,false,z.payload);
        else
            w = mt_dwm_frame(z.seed,z.address,cfg,crc,false);
        end
        other = mt_band_rx(w,z.rays,fs);
        shift = round(z.offset_ns*fs/1e9);
        ids = max(1,1-shift):min(numel(other),numel(rx)-shift);
        rx(ids+shift) = rx(ids+shift)+other(ids);
    end
    rng(o.noise_seed,"twister");
    sigma = sqrt(mean(abs(wave).^2)*10^(o.noise_relative_db/10)/2);
    rx = rx+sigma*(randn(size(rx))+1i*randn(size(rx)));
    if isfield(o,"capture_iq") && o.capture_iq
        [~,~,order] = computer;
        capture = struct("sample_hz",fs,"byte_order",order,"tx",packIQ(wave), ...
            "filter",packIQ(h),"rx",packIQ(rx),"noise_sigma",sigma);
    end
    return
elseif strcmp(o.mode,"ray")
    rx = mt_paths(wave,distance,o.direct,o.paths,fs,fc);
    rx = [rx; zeros(n+4096-numel(rx),1)];
else
    rng(o.block_seed,"twister");
    h = uwbChannel(Environment="Industrial",HasLOS=strcmp(channel,"los"), ...
        Distance=distance,SampleRate=fs,RandomStream="Global stream");
    rx = h([zeros(round(distance*fs/299792458),1);wave;zeros(4096,1)]);
    meta = info(h);
    group = meta.FrequencyFilterDelay+meta.ChannelFilterDelay;
end
if norm(rx)>0
    % Input SNR references incoherent path power. Preserve coherent fades.
    nominal = 1;
    if strcmp(o.mode,"ray")
        nominal = o.direct^2;
        for j=1:numel(o.paths), nominal = nominal+o.paths(j).gain^2; end
    end
    power = mean(abs(wave).^2)*nominal;
    if ~strcmp(o.mode,"ray"), power=sum(abs(rx).^2)/n; end
    if isfield(o,"interferers")
        for j=1:numel(o.interferers)
            z = o.interferers(j);
            if ~isfield(z,"address"), z.address = 2; end
            w = mt_dwm_frame(z.seed,z.address,cfg,crc,false);
            other = mt_paths(w,z.distance_m,z.direct,z.paths,fs,fc);
            shift = round(z.offset_ns*fs/1e9);
            ids = max(1,1-shift):min(numel(other),numel(rx)-shift);
            if ~isempty(ids) && norm(other)>0
                factor = sqrt(power*n*10^(z.relative_db/10))/norm(other);
                rx(ids+shift) = rx(ids+shift)+factor*other(ids);
            end
        end
    end
    rng(o.noise_seed,"twister");
    sigma = sqrt(power*10^(-o.snr_db/10)/2);
    rx = rx+sigma*(randn(size(rx))+1i*randn(size(rx)));
else
    rx = [];
end
end

function [r,detail] = decode(rx,bits,group,o,receiver,ref,n,fs,cfg,crc,correlation)
modes = string(o.equalizer);
if modes=="hybrid", modes = ["peak","mmse","rake"]; end
sync = [];
detail = struct("recover_s",0,"payload_s",0,"crc_s",0);
checked = false;
for k=1:numel(modes)
    o.equalizer = modes(k);
    stageStart = tic;
    [segment,r,sync] = mt_recover(rx,ref,n,group,fs,receiver,o,sync,correlation);
    detail.recover_s = detail.recover_s + toc(stageStart);
    payload = [];
    if ~isempty(segment)
        stageStart = tic;
        payload = lrwpanWaveformDecoder(segment,cfg);
        detail.payload_s = detail.payload_s + toc(stageStart);
        if numel(payload)==256
            payload = double(payload(:));
            stageStart = tic;
            [~,bad] = crcDetect(payload,crc);
            detail.crc_s = detail.crc_s + toc(stageStart);
            checked = true;
            r.status = "crc";
            if ~bad
                r.status = "foreign";
                if isfield(o,"payload")
                    % Only decoded bits can cross the device boundary.
                    persistent hexBytes
                    if isempty(hexBytes), hexBytes = dec2hex(0:255,2).'; end
                    bytes = [128 64 32 16 8 4 2 1]*reshape(payload(1:240),8,[]);
                    r.decoded_hex = reshape(hexBytes(:,bytes+1),1,[]);
                    r.status = "ok";
                    r.tof_ns = r.first_ns;
                elseif all(payload(1:32)==double(bitget(uint32(o.address),32:-1:1).'))
                    r.status = "ok";
                    r.tof_ns = r.first_ns;
                end
            end
        end
    end
    if k==1, initial = r.status; end
    % Repeat only the decoder, never the channel or the MAC transmission.
    if ~any(r.status==["decode","crc"]), break; end
end
if checked && strcmp(o.mode,"sionna")
    r.crc_checked = true;
    r.crc_ok = ~bad;
end
r.decoder_used = modes(k);
r.initial_status = initial;
r.fallback = k>1;
% Evaluator only, after the receiver decision.
if numel(payload)==256
    r.bit_errors = sum(payload~=bits);
    r.bits = numel(bits);
end
end
