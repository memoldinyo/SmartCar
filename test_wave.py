"""Synthetic gesture paths and simulated model output. No camera or motors."""
import time
import unittest
from unittest.mock import patch
import numpy as np
from wave_gesture import (Tracker, Pose, WaveViewer, FRESH, prepare, decode,
                          WIDTH, HEIGHT, draw_joints, COLORS)

SWEEP = [0,.28,.59,.22,-.28,-.45,.02,.47,.15,-.4]

def pose(x,hand=None,side=0):
    return Pose(x,.48,.13,(hand,None) if not side else (None,hand),(.12,.22,.46,.99))


class TestWave(unittest.TestCase):
    def feed(self,seq):
        tracker=Tracker()
        return [tracker.update(persons,30+i*.12) for i,persons in enumerate(seq)]

    def test_wave_directions(self):
        for x,side in ((.22,'links'),(.5,'mittig'),(.74,'rechts')):
            for hand in (0,1):
                _,target=self.feed([[pose(x,v,hand)] for v in SWEEP])[-1]
                self.assertEqual(target[0],side)

    def test_no_static_walking_or_single_raise(self):
        for movement in ([.3]*10, [None]*5+[.4]*5, [v/10 for v in SWEEP], SWEEP[:6]):
            self.assertTrue(all(b is None for a,b in self.feed(
                [[pose(.2+i*.03,v)] for i,v in enumerate(movement)])))

    def test_direction_stable_at_boundaries_and_follows_real_movement(self):
        for sign,label in ((1,'rechts'),(-1,'links')):
            tracker=Tracker()
            for i,v in enumerate(SWEEP):
                tracker.update([pose(.5+sign*.09,v)],1+i*.12)
            for i,d in enumerate((.101,.097,.11,.09,.13,.099,.085,.07)):
                _,target=tracker.update([pose(.5+sign*d)],2.2+i*.1)
                self.assertEqual(target[0],label if 4<=i<=6 else 'mittig')

    def test_multiple_people(self):
        seq=[[pose(.2,v),pose(.8)] for v in SWEEP]
        for row in seq[::2]:
            row.reverse()
        self.assertEqual(self.feed(seq)[-1][1][0],'links')
        text,target=self.feed([[pose(.2,v),pose(.8,v)] for v in SWEEP])[-1]
        self.assertIsNone(target)
        self.assertIn('Mehrere',text)

    def test_target_loss_and_timeout(self):
        tracker=Tracker()
        for i,v in enumerate(SWEEP):
            text,target=tracker.update([pose(.4,v)],1+i*.12)
        self.assertIsNotNone(target)
        self.assertIsNone(tracker.update([],2.2)[1])
        self.assertIsNone(tracker.update([pose(.4,.3)],2.3)[1])
        self.assertIsNone(tracker.update([pose(.4,.2)],4)[1])

    def test_stale_frame_and_mode_reset(self):
        view=WaveViewer()
        view.result=(time.monotonic()-FRESH-.1,'old',('links',()),())
        self.assertIsNone(view.status()[1])
        view.result=(time.monotonic(),'ok',('links',()),())
        view.reset()
        self.assertIsNone(view.status()[1])

    def test_decode_and_confidence(self):
        rows=np.zeros((6,56),np.float32)
        row=rows[0]
        row[51:]=[.1,.1,.9,.9,.82]
        keypoints=row[:51].reshape(17,3)
        keypoints[5]=.5,.4,.7
        keypoints[6]=.5,.6,.7
        keypoints[7]=.4,.33,.6
        keypoints[9]=.24,.27,.68
        rect=(0,0,WIDTH,HEIGHT)
        p=decode(rows,rect)[0]
        self.assertAlmostEqual(p.x,.5,4)
        self.assertAlmostEqual(p.hands[0],-.65,4)
        self.assertIsNone(p.hands[1])
        keypoints[9,2]=.1
        self.assertIsNone(decode(rows,rect)[0].hands[0])
        keypoints[6,2]=.1
        self.assertEqual(decode(rows,rect),[])

    def model_pose(self, offset, wrist_y=.52, elbow_score=.6, wrist_score=.55, side=0):
        row=np.zeros(56,np.float32)
        row[51:]=[.1,.1,.95,.9,.82]
        pts=row[:51].reshape(17,3)
        pts[5]=.5,.4,.7
        pts[6]=.5,.6,.7
        pts[7+side]=.71,.42+.2*side,elbow_score
        pts[9+side]=wrist_y,.4+.2*side+.2*offset,wrist_score
        return decode([row],(0,0,WIDTH,HEIGHT))[0]

    def test_shoulder_level_both_arms_with_dropout(self):
        for side in (0,1):
            seq=[[self.model_pose(v,side=side,wrist_score=.1 if i==3 else .5)]
                 for i,v in enumerate(SWEEP)]
            self.assertEqual(self.feed(seq)[-1][1][0],'mittig')

    def test_reject_low_invisible_unreliable_and_jitter(self):
        for kw in (dict(wrist_y=.63),dict(wrist_score=.12),dict(elbow_score=.1)):
            seq=[[self.model_pose(v,**kw)] for v in SWEEP]
            self.assertTrue(all(b is None for _,b in self.feed(seq)))
        self.assertTrue(all(b is None for _,b in self.feed(
            [[self.model_pose(v*.22)] for v in SWEEP*2])))
        self.assertIsNotNone(self.model_pose(.2,wrist_y=.25,elbow_score=.1).hands[0])

    def test_overlay_colors_missing_points_and_expiry(self):
        p=self.model_pose(-.6)
        for width,height in ((320,240),(640,480),(1280,720)):
            img=np.zeros((height,width,3),np.uint8)
            draw_joints(img,[p])
            for i,pt in enumerate(p.joints):
                if pt:
                    x,y=pt
                    self.assertEqual(tuple(img[round(y*(height-1)),round(x*(width-1))]),COLORS[i//2])
            self.assertTrue(np.all(img[0,0]==0))
        v=WaveViewer()
        v.result=(time.monotonic()-FRESH-.1,'old',None,[p])
        self.assertFalse(v.snapshot()[2])
        self.assertIsNone(self.model_pose(.2,wrist_score=.1).joints[4])
        self.assertIsNone(self.model_pose(.2,wrist_y=-.1).joints[4])

    def test_reduced_sweep_and_no_mixed_hands(self):
        seq=[[self.model_pose(v)] for v in [0,.16,.34,.18,0,.2,.34]]
        self.assertIsNotNone(self.feed(seq)[-1][1])
        seq=[[self.model_pose(.4 if i%2 else -.4,side=i%2)] for i in range(14)]
        self.assertTrue(all(b is None for _,b in self.feed(seq)))

    def test_private_status_and_no_image(self):
        import socket
        import tempfile
        from pathlib import Path
        import wave_gesture
        with tempfile.TemporaryDirectory() as tmp, patch.object(wave_gesture, 'MODEL_DIR', Path(tmp)):
            wave_gesture.report_local('leer', [])
            self.assertFalse(list(Path(tmp).iterdir()))
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
                client.settimeout(.5)
                client.bind(str(Path(tmp)/'wave-test.sock'))
                wave_gesture.report_local('Hand bereit', [self.model_pose(.2)])
                self.assertEqual(client.recv(1024).decode(),'Hand bereit x=50% S=2 E=1 H=1 bereit=1')

    def test_preprocessing(self):
        for h,w in ((480,640),(720,1280),(240,320)):
            image=np.zeros((h,w,3),np.uint8)
            image[:,:,2]=200
            rgb,rect=prepare(image)
            self.assertEqual(rgb.shape,(HEIGHT,WIDTH,3))
            self.assertEqual(rgb[80,112].tolist(),[200,0,0])
            self.assertAlmostEqual(rect[2]/rect[3],w/h,delta=.01)


if __name__=='__main__':
    unittest.main()
