function [out,info] = mt_recover(rx,ref,n,group,fs,receiver,o)
% Receiver sees only samples, the training field and nominal frame parameters.
m = numel(ref);
count = numel(rx)-n+1;
L = 2^nextpow2(m+count-1);
persistent ac oldRef spectrum
if isempty(ac) || numel(spectrum)~=L || ~isequal(oldRef,ref)
    oldRef = ref;
    ac = xcorr(ref,512,"coeff");
    spectrum = conj(fft(ref,L));
end
corr = ifft(fft(rx(1:m+count-1),L).*spectrum);
corr = corr(1:count)/sum(abs(ref).^2);
amp = abs(corr);
amp(1:group) = 0;
[v,peak] = max(amp);
score = v*norm(ref)/max(eps,norm(rx(peak:peak+m-1)));
out = [];
info = struct("status","sync","score",score);
if score<o.sync_min
    return
end
% Subtract the known header autocorrelation lobe before selecting more paths.
% Restrict the search to +/-128 ns to exclude SYNC repetitions.
lo = max(group+1,peak-256);
hi = min(count,peak+256);
region = (lo:hi)';
residual = corr(region);
floorLevel = median(amp);
cut = max(.10*v,floorLevel+8*median(abs(amp-floorLevel)));
fingers = [];
weights = [];
for j=1:8
    [height,local] = max(abs(residual));
    if j>1 && height<cut, break; end
    q = region(local);
    fingers(end+1) = q;
    weights(end+1) = residual(local);
    delta = 0;
    if local>1 && local<numel(region)
        aa=abs(residual(local-1)); cc=abs(residual(local+1));
        if 2*height>aa+cc
            delta=max(-.5,min(.5,(cc-aa)/(2*(2*height-aa-cc))));
        end
    end
    r = region-q+513;
    side = max(1,min(numel(ac),r-sign(delta)));
    pulse = (1-abs(delta))*ac(r)+abs(delta)*ac(side);
    residual = residual-weights(end)*pulse/pulse(local);
    for pos=fingers, residual(abs(region-pos)<4)=0; end
end
first = peak;
if ~strcmp(receiver,"peak")
    threshold = o.threshold*v;
    if strcmp(receiver,"adaptive"), threshold = max(cut,threshold); end
    first = min([peak fingers(abs(weights)>=threshold)]);
end
u = 0;
if first>1+group && first<count
    a=amp(first-1); b=amp(first); c=amp(first+1);
    if 2*b>a+c, u = max(-.5,min(.5,(c-a)/(2*(2*b-a-c)))); end
end
info.first_ns = max(0,first-1-group+u)*1e9/fs;
info.peak_ns = (peak-1-group)*1e9/fs;
info.cir_ns = (fingers-1-group)*1e9/fs;
info.cir_i = real(weights);
info.cir_q = imag(weights);
info.status = "decode";
switch string(o.equalizer)
    case "peak"
        z = rx(peak-1+(1:n))/corr(peak);
    case "rake"
        z = complex(zeros(n,1));
        for j=1:numel(fingers)
            q = fingers(j);
            z = z+conj(weights(j))*rx(q-1+(1:n));
        end
        z = z/sum(abs(weights).^2);
    case {"lms","mmse"}
        % Fractionally spaced FIR, trained exclusively on the known preamble.
        % Apply the same filter to the whole frame with its reference delay removed.
        taps = o.taps;
        center = (taps-1)/2;
        x = [zeros(taps,1);rx/corr(peak);zeros(taps,1)];
        target = (taps+1:2:min(m-taps,16384))';
        X = x(taps+peak-1+target+(center:-1:-center));
        y = ref(target);
        w = complex(zeros(taps,1));
        w(center+1) = 1;
        if strcmp(o.equalizer,"mmse")
            % Empirical linear MMSE, with small diagonal loading for conditioning.
            R = X'*X;
            w = (R+eye(taps)*(.001*trace(R)/taps))\(X'*y);
        else
            % Normalized LMS. No payload-directed updates.
            for j=1:numel(y)
                row = X(j,:);
                e = y(j)-row*w;
                w = w + row'*(.24*e/(row*row'+.01));
            end
        end
        z = filter(w,1,x);
        z = z(taps+peak-1+center+(1:n));
    otherwise
        error("Unknown data receiver")
end
info.training_nmse = sum(abs(z(1:m)-ref).^2)/sum(abs(ref).^2);
out = real(z(:));
end
