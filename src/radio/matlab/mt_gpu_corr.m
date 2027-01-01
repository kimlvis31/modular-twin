function corr = mt_gpu_corr(signals,ref,count)
% Each column is a separate synchronization window. No padding across packets.
L = 2^nextpow2(size(signals,1));
persistent oldRef spectrum
if isempty(spectrum) || numel(spectrum)~=L || ~isequal(oldRef,ref)
    spectrum = gpuArray(conj(fft(ref,L)));
    oldRef = ref;
end
values = ifft(fft(gpuArray(signals),L,1).*spectrum,[],1);
corr = gather(values(1:count,:));
end
