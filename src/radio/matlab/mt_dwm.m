function result = mt_dwm(distance,channel,receiver,settings)
% DWM3001CDK-oriented experimental BPRF link. No vendor firmware is emulated.
job = struct("distance",distance,"model",channel);
rows = mt_dwm_group(job,{jsondecode(settings)},receiver);
result = rows{1};
end
