def create(world,timeline,start,n,sensors):
    from controller.batch import RecordedMotion
    return RecordedMotion(timeline,start,n,sensors)
