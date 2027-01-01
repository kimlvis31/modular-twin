function maxError = verify_uwb_paths
% Independent full-length convolution oracle for the shortened channel kernel.
fs = 1.9968e9;
fc = 6489.6e6;
c = 299792458;
x = complex(sin((1:2048)'*.15),cos((1:2048)'*.28));
maxError = 0;
for delay = [0 0.25 11.9 12 12.6 300.5 507.75 4095.9]
    d = delay*c/fs;
    for gain = [0 1]
        for extra = [0 .25 22.5]
            paths = [];
            if extra>0 && delay+extra<4096
                paths = struct('length_m',(delay+extra)*c/fs,'gain',.35,'phase_rad',-.4);
            end
            [y,h] = mt_paths(x,d,gain,paths,fs,fc);
            reference = conv(x,h);
            reference = reference(13:end);
            assert(isequal(size(y),size(reference)));
            maxError = max(maxError,max(abs(y-reference)));
            assert(all(abs(y-reference)<=1e-8+1e-10*abs(reference)));
        end
    end
end
end
