using System;
using System.IO;
using UnityEditor;
using UnityEngine;

public static class EgoPersistentCalibrationSelfTest
{
    private static void Require(bool ok, string message) { if (!ok) throw new Exception(message); }
    [MenuItem("EgoCapture/Verify persistent calibration")]
    public static void Run()
    {
        var fusion = new EgoWristFusion(); fusion.BeginCalibrationVideo();
        var joints = new Pose[26]; var valid = new bool[26];
        for (int j = 0; j < 26; j++) valid[j] = true;
        Vector3 offset = new Vector3(0.02f, -0.03f, 0.01f);
        Quaternion mountRotation = Quaternion.Euler(15, -20, 8);
        Pose lastTracker = default;
        for (int i = 0; i < 2700; i++)
        {
            double t = i / 90.0;
            var tracker = new Pose(new Vector3(0.2f + i * 0.00002f, 0.9f, 0.45f), Quaternion.Euler(0, (float)t * 2, 0));
            Vector3 noise = new Vector3(Mathf.Sin(i) * 0.001f, 0, 0);
            if (i % 71 == 0) noise += new Vector3(0.10f, 0, 0);
            Pose wrist = new Pose(tracker.position + tracker.rotation * (offset + noise), tracker.rotation * mountRotation);
            for (int j = 0; j < 26; j++) joints[j] = wrist;
            var result = fusion.Process(t, true, tracker, true, joints, valid);
            Require(!result.calibrationFrozen && result.source == "pico_calibrating", "Calibration video froze early");
            lastTracker = tracker;
        }
        var left = fusion.FinishCalibrationVideo(2);
        Require(left.samples > 2500 && left.observed_samples == 2700, "Did not use the long video samples");
        Require(Vector3.Distance(left.offset, offset) < 0.001f, "Robust offset estimate failed");
        Require(Quaternion.Angle(left.rotation, mountRotation) < 0.05f, "Rotation estimate failed");
        var right = JsonUtility.FromJson<EgoWristMountCalibration>(JsonUtility.ToJson(left)); right.tracker_id = 1;
        var profile = new EgoWristCalibrationProfile { calibration_id = "persistent-self-test", device_id = "device-test",
            created_utc = DateTime.UtcNow.ToString("O"), source_episode = "calibration-test", left = left, right = right };
        string directory = Path.Combine(Path.GetTempPath(), "ego-calibration-" + Guid.NewGuid().ToString("N"));
        string path = Path.Combine(directory, "wrist_calibration.json");
        try
        {
            profile.Save(path);
            var loaded = EgoWristCalibrationProfile.Load(path, "device-test");
            Require(loaded != null && EgoWristCalibrationProfile.Load(path, "wrong-device") == null, "Profile device validation failed");
            var restored = new EgoWristFusion(); restored.InstallCalibration(loaded.left);
            for (int episode = 0; episode < 3; episode++)
            {
                restored.ResetMotionHistory();
                for (int frame = 0; frame < 100; frame++)
                {
                    for (int j = 0; j < 26; j++) joints[j] = new Pose(lastTracker.position + lastTracker.rotation * (offset + Vector3.one * 0.02f), lastTracker.rotation * mountRotation);
                    var result = restored.Process(frame / 90.0, true, lastTracker, true, joints, valid);
                    Require(result.source == "tracker_root_pico_fingers" && result.calibrationFrozen, "Task did not begin fused on frame zero");
                    Require(Vector3.Distance(result.trackerLocalWristOffset, loaded.left.offset) < 1e-7f, "Task changed the saved mount");
                    Require(result.calibrationSamples == left.samples, "Task recalibrated the wrist");
                }
            }
            var incomplete = new EgoWristFusion(); incomplete.BeginCalibrationVideo();
            bool rejected = false; try { incomplete.FinishCalibrationVideo(2); } catch (InvalidOperationException) { rejected = true; }
            Require(rejected && EgoWristCalibrationProfile.Load(path, "device-test") != null, "Failed replacement destroyed saved calibration");
            Require(!new EgoWristCalibrationProfile { calibration_id = "same-ids", left = left, right = left }.Valid, "Duplicate Tracker IDs accepted");
        }
        finally { if (Directory.Exists(directory)) Directory.Delete(directory, true); }
        Debug.Log("EGO_PERSISTENT_CALIBRATION_SELF_TEST_PASS: full 30-second collection, outlier rejection, persistent restore, first-frame fusion across three recordings, failed replacement protection");
    }
}
