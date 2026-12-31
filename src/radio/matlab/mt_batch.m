function encoded = mt_batch(input,receiver)
% Only independent packets of the same leg. Each packet owns its RNG seeds.
jobs = jsondecode(input);
rows = cell(numel(jobs),1);
for k=1:numel(jobs)
    j = jobs(k);
    if j.dwm
        rows{k} = mt_dwm(j.distance,j.model,receiver,j.settings);
    else
        rows{k} = mt_packet(j.distance,j.model,receiver,j.settings);
    end
end
encoded = jsonencode(rows);
end
