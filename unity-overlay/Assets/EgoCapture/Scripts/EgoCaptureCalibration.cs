using System;
using System.IO;
using UnityEngine;
using UnityEngine.XR.Hands;
using UnityEngine.XR.Management;
using Unity.XR.PXR;

public sealed partial class EgoCaptureRecorder
{
    public const double CalibrationVideoSeconds = 30;
    private EgoWristCalibrationProfile wristCalibration;
    private bool wristCalibrationReady, calibrationVideo;
    private string calibrationMessage = "not_calibrated";
    private string recordingKind = "task";
    private string WristCalibrationPath => Path.Combine(Application.persistentDataPath, "wrist_calibration.json");

    private void LoadWristCalibration()
    {
        wristCalibration = EgoWristCalibrationProfile.Load(WristCalibrationPath, SystemInfo.deviceUniqueIdentifier);
        calibrationMessage = wristCalibration == null ? "not_calibrated" : "saved_waiting_wrist_verification";
    }

    private void InstallWristCalibration()
    {
        leftFusion.InstallCalibration(wristCalibration.left);
        rightFusion.InstallCalibration(wristCalibration.right);
        selectedLeftWristTrackerId = wristCalibration.left.tracker_id;
        selectedRightWristTrackerId = wristCalibration.right.tracker_id;
        wristCalibrationReady = true;
        calibrationMessage = "locked";
    }

    private void UpdateSavedCalibrationPreview()
    {
        if (recording || finalizing || paused || calibrationVideo || !cameraCapturing || wristCalibration == null) return;
        if (handSubsystem == null || !handSubsystem.running)
            handSubsystem = XRGeneralSettings.Instance?.Manager?.activeLoader?.GetLoadedSubsystem<XRHandSubsystem>();
        bool running = handSubsystem != null && handSubsystem.running;
        ReadMacHand(running ? handSubsystem.leftHand : default, running, out var left, out var lv);
        ReadMacHand(running ? handSubsystem.rightHand : default, running, out var right, out var rv);
        validTrackerPoses.Clear();
        foreach (long id in trackerIds)
        {
            var location = new MotionTrackerLocation(); bool valid = false;
            if (PXR_MotionTracking.GetMotionTrackerLocation(id, ref location, ref valid) == 0 && valid)
                validTrackerPoses[id] = new Pose(location.pose.Position.ToVector3(), location.pose.Orientation.ToQuat());
        }
        double now = Time.realtimeSinceStartupAsDouble;
        if (!wristCalibrationReady)
        {
            pairing.Process(now, lv[1], left[1].position, rv[1], right[1].position, validTrackerPoses);
            if (pairing.Left.SelectedId == 0 || pairing.Right.SelectedId == 0 ||
                !lv[1] || !rv[1] || !validTrackerPoses.TryGetValue(pairing.Left.SelectedId, out var lt) ||
                !validTrackerPoses.TryGetValue(pairing.Right.SelectedId, out var rt)) return;
            // Runtime IDs may be reassigned after reconnecting. Verify the saved
            // mount against both currently observed wrists before activating it.
            if (Vector3.Distance(lt.position + lt.rotation * wristCalibration.left.offset, left[1].position) > 0.08f ||
                Vector3.Distance(rt.position + rt.rotation * wristCalibration.right.offset, right[1].position) > 0.08f)
            { calibrationMessage = "saved_mount_mismatch"; return; }
            if (wristCalibration.left.tracker_id != pairing.Left.SelectedId || wristCalibration.right.tracker_id != pairing.Right.SelectedId)
            {
                wristCalibration.left.tracker_id = pairing.Left.SelectedId;
                wristCalibration.right.tracker_id = pairing.Right.SelectedId;
                try { wristCalibration.Save(WristCalibrationPath); }
                catch (Exception e) { Debug.LogWarning("EgoCapture save Tracker bindings: " + e.Message); }
            }
            InstallWristCalibration();
        }
        bool leftValid = validTrackerPoses.TryGetValue(selectedLeftWristTrackerId, out var lp);
        bool rightValid = validTrackerPoses.TryGetValue(selectedRightWristTrackerId, out var rp);
        var lf = leftFusion.Process(now, leftValid, lp, lv[1], left, lv);
        var rf = rightFusion.Process(now, rightValid, rp, rv[1], right, rv);
        SetMacRecordedHands(left, right, lv, rv, lf, rf);
    }

    private void BeginWristCalibrationVideo()
    {
        calibrationVideo = true;
        recordingKind = "calibration";
        wristCalibrationReady = false;
        calibrationMessage = "collecting_30_seconds";
        leftFusion.BeginCalibrationVideo();
        rightFusion.BeginCalibrationVideo();
        pairing.Reset();
        selectedLeftWristTrackerId = selectedRightWristTrackerId = 0;
    }

    private void FinishWristCalibrationVideo(EgoCaptureDataWriter data, string reason, double duration, bool videoSaved)
    {
        if (!calibrationVideo) return;
        try
        {
            if (!videoSaved || duration < 25 || (reason != "calibration_complete" && reason != "mac_stop" && reason != "volume_minus"))
                throw new InvalidOperationException("Calibration video must finish with at least 25 seconds of recording");
            var next = new EgoWristCalibrationProfile {
                calibration_id = Guid.NewGuid().ToString("N"), created_utc = DateTime.UtcNow.ToString("O"),
                device_id = SystemInfo.deviceUniqueIdentifier, source_episode = Path.GetFileName(sessionDirectory),
                left = leftFusion.FinishCalibrationVideo(selectedLeftWristTrackerId),
                right = rightFusion.FinishCalibrationVideo(selectedRightWristTrackerId)
            };
            next.Save(WristCalibrationPath);
            wristCalibration = next;
            InstallWristCalibration();
            data?.SetWristCalibration(next, "calibration", "saved");
            data?.Event("wrist_calibration_saved", Time.realtimeSinceStartupAsDouble, next.calibration_id);
        }
        catch (Exception e)
        {
            calibrationMessage = "calibration_failed: " + e.Message;
            data?.SetWristCalibration(null, "calibration", calibrationMessage);
            data?.Event("wrist_calibration_failed", Time.realtimeSinceStartupAsDouble, e.Message);
            // A failed replacement never overwrites the previously saved mount.
            pairing.Reset();
            wristCalibrationReady = false;
            if (wristCalibration != null)
            { leftFusion.InstallCalibration(wristCalibration.left); rightFusion.InstallCalibration(wristCalibration.right); }
            else { leftFusion.Reset(); rightFusion.Reset(); }
        }
        finally { calibrationVideo = false; }
    }
}
