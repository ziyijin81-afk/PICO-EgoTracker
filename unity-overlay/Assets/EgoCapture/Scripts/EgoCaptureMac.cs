using System;
using System.IO;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using UnityEngine;
using UnityEngine.XR;
using UnityEngine.XR.Hands;
using UnityEngine.XR.Management;
using Unity.XR.PXR;

[Serializable] public sealed class EgoMacJoint
{
    public bool valid;
    public float x, y, z, qx, qy, qz, qw;
    public static EgoMacJoint From(Pose pose, bool valid)
    {
        Pose p = EgoRosCaptureWriter.PoseToFlu(pose);
        return new EgoMacJoint { valid = valid, x = p.position.x, y = p.position.y, z = p.position.z,
            qx = p.rotation.x, qy = p.rotation.y, qz = p.rotation.z, qw = p.rotation.w };
    }
}
[Serializable] public sealed class EgoMacHand
{
    public int valid_count, calibration_samples;
    public string tracker_id, source;
    public EgoMacJoint[] raw, fused;
}
[Serializable] public sealed class EgoMacTracker { public string id; public EgoMacJoint pose; }
[Serializable] public sealed class EgoMacStatus
{
    public string protocol = "pico_mac/1.0", coordinate_frame = "pico_tracking_flu";
    public int build_code = EgoMacBridge.BuildCode;
    public string state, camera, session, error, last_command_id, last_command_result;
    public bool ready, recording, saving, camera_eef_valid;
    public bool calibration_ready;
    public string calibration_status, calibration_id, recording_kind;
    public bool keep_awake_enterprise, proximity_sensor_off, is_charging;
    public int battery_percent = -1;
    public float battery_temp_c = -1f;
    public double seconds;
    public long timestamp_ms;
    public int pose_frames, video_frames;
    public EgoMacHand left, right;
    public EgoMacTracker[] trackers;
}

public sealed partial class EgoCaptureRecorder
{
    private Pose[] macLeft, macRight;
    private bool[] macLeftValid, macRightValid;
    private EgoWristFusion.Result macFusedLeft, macFusedRight;
    private Texture2D macPreview;
    private byte[] macRgb;
    private long macPreviewTime;
    private EgoCaptureDataWriter.SessionMetadata macPreviousSession;
    private bool macPreviousSessionChecked;

    private void SetMacRecordedHands(Pose[] l, Pose[] r, bool[] lv, bool[] rv,
        EgoWristFusion.Result lf, EgoWristFusion.Result rf)
    { macLeft = l; macRight = r; macLeftValid = lv; macRightValid = rv; macFusedLeft = lf; macFusedRight = rf; }

    public string MacControl(string action)
    {
        if (action == "stop")
        {
            if (!recording) return "not_recording";
            StopRecording("mac_stop"); return "stopping";
        }
        if (action != "start" && action != "calibrate") return "unknown_command";
        if (recording) return "already_recording";
        if (finalizing) return "saving";
        if (paused || !cameraCapturing || cameraResumePending) return "camera_not_ready";
        if (action == "calibrate")
        {
            if (trackerIds.Count < 2) return "two_trackers_required";
            StartRecording("calibration_start"); return recording ? "started" : "start_failed";
        }
        if (trackerIds.Count > 0 && !wristCalibrationReady) return "calibration_required";
        StartRecording("mac_start"); return recording ? "started" : "start_failed";
    }

    public EgoMacStatus MacSnapshot(string commandId, string commandResult)
    {
        if (!macPreviousSessionChecked)
        {
            macPreviousSessionChecked = true;
            string directory = Path.Combine(Application.persistentDataPath, "Recordings");
            if (Directory.Exists(directory))
            {
                string[] sessions = Directory.GetDirectories(directory); Array.Sort(sessions, StringComparer.Ordinal);
                for (int i = sessions.Length - 1; i >= 0; i--)
                {
                    try
                    {
                        var metadata = JsonUtility.FromJson<EgoCaptureDataWriter.SessionMetadata>(
                            File.ReadAllText(Path.Combine(sessions[i], "metadata.json")));
                        if (metadata.session_state == "recording") continue;
                        macPreviousSession = metadata; break;
                    }
                    catch (Exception) { }
                }
            }
        }
        var status = new EgoMacStatus {
            ready = cameraCapturing && !cameraResumePending && !paused && !finalizing && !disposed,
            recording = recording, saving = finalizing, camera = cameraStatus,
            state = paused ? "paused" : recording ? "recording" : finalizing ? "saving" :
                !string.IsNullOrEmpty(recordingError) ? "error" : cameraCapturing && !cameraResumePending ? "ready" : "starting",
            session = string.IsNullOrEmpty(sessionDirectory) ? "" : Path.GetFileName(sessionDirectory),
            seconds = recording ? Time.realtimeSinceStartupAsDouble - startMono : savedSeconds,
            pose_frames = poseFrames, video_frames = videoFrames, error = recordingError ?? "",
            camera_eef_valid = captureData != null && captureData.Eef.CameraExtrinsicsValid,
            timestamp_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
            last_command_id = commandId, last_command_result = commandResult
        };
        status.calibration_ready = wristCalibrationReady;
        status.calibration_status = calibrationMessage;
        status.calibration_id = wristCalibration?.calibration_id ?? "";
        status.recording_kind = recordingKind;
        RefreshBatteryTelemetry();
        status.keep_awake_enterprise = screenOffNeverConfirmed || autoSleepChanged || proximitySensorChanged;
        status.proximity_sensor_off = proximitySensorChanged;
        status.battery_percent = cachedBatteryPercent;
        status.battery_temp_c = cachedBatteryTempC;
        status.is_charging = cachedIsCharging;
        if (string.IsNullOrEmpty(sessionDirectory) && macPreviousSession != null)
        {
            status.session = macPreviousSession.episode_id;
            status.seconds = macPreviousSession.duration_seconds;
            status.pose_frames = macPreviousSession.pose_frames;
            status.video_frames = macPreviousSession.video_frames;
        }
        Pose[] left, right; bool[] lv, rv;
        if ((recording || wristCalibrationReady) && macLeft != null)
        { left = macLeft; right = macRight; lv = macLeftValid; rv = macRightValid; }
        else
        {
            var loader = XRGeneralSettings.Instance?.Manager?.activeLoader;
            if (handSubsystem == null || !handSubsystem.running) handSubsystem = loader?.GetLoadedSubsystem<XRHandSubsystem>();
            bool running = handSubsystem != null && handSubsystem.running;
            ReadMacHand(running ? handSubsystem.leftHand : default, running, out left, out lv);
            ReadMacHand(running ? handSubsystem.rightHand : default, running, out right, out rv);
        }
        status.left = MacHand(left, lv, recording || wristCalibrationReady ? macFusedLeft : default, recording || wristCalibrationReady ? selectedLeftWristTrackerId : 0);
        status.right = MacHand(right, rv, recording || wristCalibrationReady ? macFusedRight : default, recording || wristCalibrationReady ? selectedRightWristTrackerId : 0);
        var trackers = new List<EgoMacTracker>();
        foreach (long id in trackerIds)
        {
            var location = new MotionTrackerLocation(); bool valid = false;
            int result = PXR_MotionTracking.GetMotionTrackerLocation(id, ref location, ref valid);
            trackers.Add(new EgoMacTracker { id = id.ToString(), pose = EgoMacJoint.From(
                result == 0 && valid ? new Pose(location.pose.Position.ToVector3(), location.pose.Orientation.ToQuat()) :
                    new Pose(Vector3.zero, Quaternion.identity), result == 0 && valid) });
        }
        status.trackers = trackers.ToArray(); return status;
    }
    private static void ReadMacHand(XRHand hand, bool running, out Pose[] poses, out bool[] valid)
    {
        poses = new Pose[26]; valid = new bool[26];
        for (int i = 0; i < 26; i++)
        {
            valid[i] = running && hand.isTracked && hand.GetJoint(PoseJointOrder[i]).TryGetPose(out poses[i]);
            if (!valid[i]) poses[i] = new Pose(Vector3.zero, Quaternion.identity);
        }
    }
    private static EgoMacHand MacHand(Pose[] poses, bool[] valid, EgoWristFusion.Result fused, long id)
    {
        var result = new EgoMacHand { raw = new EgoMacJoint[26], fused = new EgoMacJoint[26],
            valid_count = CountValid(valid), tracker_id = id.ToString(), source = fused.source ?? "preview_pico",
            calibration_samples = fused.calibrationSamples };
        for (int i = 0; i < 26; i++)
        {
            result.raw[i] = EgoMacJoint.From(poses[i], valid[i]);
            result.fused[i] = EgoMacJoint.From(fused.joints != null ? fused.joints[i] : poses[i],
                fused.jointValid != null ? fused.jointValid[i] : valid[i]);
        }
        return result;
    }

    public unsafe byte[] MacPreviewJpeg(bool isRecording = false)
    {
        if (!cameraCapturing || cameraResumePending || paused || disposed) return null;
        var result = PXR_CameraImage.AcquireCameraImage(LeftCamera, macPreviewTime, out ulong imageId, out long time);
        if (result != PxrResult.SUCCESS) return null;
        try
        {
            if (time <= macPreviewTime) return null;
            result = PXR_CameraImage.GetCameraImageData(LeftCamera, imageId, out var raw);
            if (result != PxrResult.SUCCESS || raw.buffer == IntPtr.Zero || raw.bytesPerPixel != 4 ||
                raw.width <= 0 || raw.height <= 0 || raw.stride < raw.width * 4 ||
                raw.bufferSize < (long)raw.stride * raw.height || raw.bufferSize > 16000000) return null;
            int fullWidth = (int)raw.width, fullHeight = (int)raw.height;
            int targetW = isRecording ? 320 : 640;
            int step = Math.Max(1, (fullWidth + targetW - 1) / targetW), width = fullWidth / step, height = fullHeight / step;
            if (width <= 0 || height <= 0) return null;
            long maxOffset = (long)(height - 1) * step * raw.stride + (long)(width - 1) * step * 4 + 4;
            if (maxOffset > raw.bufferSize) return null;
            if (macRgb == null || macRgb.Length != width * height * 3) macRgb = new byte[width * height * 3];
            byte* srcBase = (byte*)raw.buffer.ToPointer();
            int stride = (int)raw.stride;
            for (int y = 0; y < height; y++)
            {
                byte* srcRow = srcBase + y * step * stride;
                int dstRow = y * width * 3;
                for (int x = 0; x < width; x++)
                {
                    int srcOff = x * step * 4;
                    int dst = dstRow + x * 3;
                    macRgb[dst] = srcRow[srcOff];
                    macRgb[dst + 1] = srcRow[srcOff + 1];
                    macRgb[dst + 2] = srcRow[srcOff + 2];
                }
            }
            if (macPreview == null || macPreview.width != width || macPreview.height != height)
            {
                if (macPreview != null) Destroy(macPreview);
                macPreview = new Texture2D(width, height, TextureFormat.RGB24, false);
            }
            macPreview.LoadRawTextureData(macRgb);
            macPreviewTime = time;
            return macPreview.EncodeToJPG(isRecording ? 45 : 55);
        }
        finally { PXR_CameraImage.ReleaseCameraImage(LeftCamera, imageId); }
    }
    public void DisposeMacPreview() { if (macPreview != null) Destroy(macPreview); }
}
