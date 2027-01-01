function encoded = mt_batch(input,receiver,matrix)
% Each job is independently confirmed by its own MAC before entering this group.
if nargin<3, matrix = false; end
jobs = jsondecode(input);
rows = cell(numel(jobs),1);
widths = [];
k = 1;
while k<=numel(jobs)
    j = jobs(k);
    if matrix && j.dwm
        % Never combine channels or variable-length industrial responses.
        first = jsondecode(j.settings);
        options = {first};
        last = k;
        if first.gpu_fft && any(string(first.mode)==["ray","sionna"])
            % Allow eight complex double FFT buffers per column plus workspace.
            % The synchronization window fits in 131072 points for this profile.
            gpu = gpuDevice;
            bytesPerColumn = 8 * 16 * 131072;
            columns = max(1,min(8,floor(double(gpu.AvailableMemory)/(4*bytesPerColumn))));
            limit = min(k+columns-1,numel(jobs));
            while last<limit && jobs(last+1).dwm
                next = jsondecode(jobs(last+1).settings);
                if ~next.gpu_fft || next.channel_number~=first.channel_number || ~strcmp(next.mode,first.mode)
                    break
                end
                options{end+1} = next;
                last = last+1;
            end
        end
        [results,width] = mt_dwm_group(jobs(k:last),options,receiver);
        rows(k:last) = results;
        if width>1, widths(end+1) = width; end
        k = last+1;
    else
        if j.dwm && isstruct(j.settings)
            result = mt_dwm_group(j,{j.settings},receiver);
            rows{k} = result{1};
        elseif j.dwm
            rows{k} = mt_dwm(j.distance,j.model,receiver,j.settings);
        else
            rows{k} = mt_packet(j.distance,j.model,receiver,j.settings);
        end
        k = k+1;
    end
end
if matrix
    encoded = jsonencode(struct("rows",{rows},"batches",numel(widths),"columns",sum(widths)));
elseif ~isempty(jobs) && isstruct(jobs(1).settings)
    encoded = ['[',strjoin(rows,','),']'];
else
    encoded = jsonencode(rows);
end
end
