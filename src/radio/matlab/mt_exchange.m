function out = mt_exchange(a,b,channel,seed,receiver,settings)
% P/R/F share a quasi-static path realization. Receiver noise is independent.
o = jsondecode(settings);
rate = 1 + o.clock_ppm(:)' * 1e-6;
delays = zeros(1,3);
for leg = 1:3
    o.noiseSeed = mod(seed + 7919*leg,2^32);
    if leg == 2
        r = mt_range(b,a,channel,o.block_seed,receiver,o);
    else
        r = mt_range(a,b,channel,o.block_seed,receiver,o);
    end
    rng(mod(seed+104729*leg,2^32),"twister");
    delays(leg) = max(0,r(5)+sum(o.antenna_ns)+o.jitter_ns*randn);
end
air = r(4)/3;
replyB = (100000 + air)/rate(2);
replyA = (150000 + air)/rate(1);
pollRx = delays(1);
respTx = pollRx + replyB;
respRx = respTx + delays(2);
finalTx = respRx + replyA;
finalRx = finalTx + delays(3);
ra = respRx*rate(1);
rb = (finalRx-respTx)*rate(2);
da = (finalTx-respRx)*rate(1);
db = (respTx-pollRx)*rate(2);
tof = max(0,(ra*rb-da*db)/(ra+rb+da+db));
out = [tof*299792458/1e9, ceil(finalRx+air),r(3),3*air,tof,delays,ra,rb,da,db];
end
