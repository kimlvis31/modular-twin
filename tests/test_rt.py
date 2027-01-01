"""SQLite transaction tests that require neither radio engine."""
from contextlib import closing
import os
from pathlib import Path
import unittest
from uuid import uuid4
from radio.rt_store import connect, store, verify


class RadioJournal(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("MT_TEST_DIR"), "provide scratch directory")
    def test_atomic_resume(self):
        file = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        cfg = {"paths_only":True}
        times = range(30,50,10)
        groups = {("t","r"):[]}
        db,n = connect(file,cfg,times,1,False)
        with closing(db):
            self.assertEqual(n,0)
            store(db,30,{},groups,6489600000,[],[0]*4)
            with self.assertRaises(ValueError):
                store(db,40,{}, {("t","r"):[(1.,)]},6489600000,[],[0]*4)
        with self.assertRaises(ValueError):
            verify(file)
        with self.assertRaises(ValueError):
            connect(file,cfg|{"seed":2},times,1,True)
        db,n = connect(file,cfg,times,1,True)
        with closing(db),db:
            self.assertEqual(n,1)
            store(db,40,{},groups,6489600000,[],[0]*4)
            db.execute("UPDATE rt_run SET complete=1")
        self.assertEqual(verify(file)["empty"],2)
        with self.assertRaises(ValueError):
            connect(file,cfg,times,1,False)
