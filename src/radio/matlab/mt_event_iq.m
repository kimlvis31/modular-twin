function [tx,rx,h,fs] = mt_event_iq(channel,seed,address,rays,varargin)
% Noise-free desired signal for one recorded MAC packet.
cfg = lrwpanHRPConfig(Mode="BPRF",Channel=channel,CodeIndex=9, ...
    PreambleDuration=64,STSPacketConfiguration=0,PSDULength=32,Ranging=true);
fs = cfg.SampleRate;
tx = mt_dwm_frame(seed,address,cfg,crcConfig(Polynomial=[16 12 5 0]),false,varargin{:});
[rx,h] = mt_event_rx(tx,rays,fs);
end
