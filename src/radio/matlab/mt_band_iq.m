function [tx,rx,h,fs] = mt_band_iq(channel,seed,address,rays,varargin)
% Use exactly the same desired TX reference as a single-frequency capture.
[tx,~,~,fs] = mt_event_iq(channel,seed,address,[],varargin{:});
[rx,h] = mt_band_rx(tx,rays,fs);
end
