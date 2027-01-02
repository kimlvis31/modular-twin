def create(names,step,stamp,commands):
    from controller.interactive import commands as frames
    return frames(names,step,stamp,{name for name in names if commands.get(name)})
