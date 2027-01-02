def create(names,step,stamp,commands):
    from controller.interactive import commands as frames
    from common.protocol import validate_commands
    result = frames(names,step,stamp,{name for name in names if commands.get(name)})
    validate_commands(result,names,step,stamp)
    return result
