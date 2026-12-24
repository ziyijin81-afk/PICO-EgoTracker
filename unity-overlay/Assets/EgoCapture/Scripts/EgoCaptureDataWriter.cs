using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;
using UnityEngine.XR;
using Unity.XR.PXR;

// Session metadata and lossless validity/clock sidecars for the original streams.
// No resampling or inferred robot actions are performed during acquisition.
public sealed class EgoCaptureDataWriter : IDisposable
{
    public const string SchemaVersion = "pico_capture/1.0";
    private static readonly CultureInfo C = CultureInfo.InvariantCulture;

    [Serializable] public sealed class CaptureConfig
    {
        public string task_id = "";
        public string task_description = "";
        public string operator_name = "";
        public string notes = "";
    }

    [Serializable] public sealed class SessionMetadata
    {
        public string schema_version = SchemaVersion;
        public string episode_id;
        public string session_state = "recording";
        public string stop_reason = "";
        public string started_utc;
        public string ended_utc = "";
        public double start_unity_monotonic_seconds;
        public long start_utc_ticks;
        public double duration_seconds;
        public string application_version;
        public string application_identifier;
        public string unity_version;
        public string device_model;
        public string device_id;
        public string operating_system;
        public CaptureConfig task;
        public string config_status;
        public string position_unit = "m";
        public string quaternion_order = "x y z w";
        public string pose_coordinate_system = "Unity tracking origin; left-handed; +x right, +y up, +z forward";
        public string preferred_pose_export = "ros/; right-handed FLU full poses plus camera-optical EEF; original Unity streams remain at session root; see ros/eef_coordinates.json";
        public string head_hand_source = "Unity XR input and XR Hands / PICO provider";
        public string tracker_position_policy = "constant positions are valid; no sensor timestamp exposed; reject only sustained optical/Tracker wrist disagreement >=0.10m for >=0.30s or jump quarantine, not position equality";
        public string tracker_source = "PXR_MotionTracking.GetMotionTrackerLocation; Unity SDK coordinates";
        public string tracking_origin_mode;
        public string sampling_stage = "Unity Update polling of latest provider poses; read times are not sensor exposure times";
        public string time_alignment = "pose_timestamps.txt and video_frames.txt share Unity realtimeSinceStartup; camera capture time is preserved as an opaque SDK value; UTC ticks are .NET ticks, 100 ns since 0001-01-01";
        public string video_file = "internal.mp4";
        public string camera_id = "XR_CAMERA_ID_RGB_LEFT_PICO";
        public int width;
        public int height;
        public int requested_camera_fps;
        public string video_status = "encoding";
        public string video_error = "";
        public string[] joint_order;
        public int required_calibration_samples = EgoWristFusion.MinimumCalibrationSamples;
        public string calibration_policy = "dedicated 30-second bilateral wrist calibration video; save Tracker-local rigid mounts and reuse across task recordings; no per-recording calibration reset";
        public string recording_kind = "task";
        public string wrist_calibration_id = "";
        public string wrist_calibration_status = "";
        public long left_tracker_id;
        public long right_tracker_id;
        public int pose_frames;
        public int video_frames;
        public int left_fused_frames;
        public int right_fused_frames;
        public int tracking_origin_changes;
        public string[] files;
    }

    [Serializable] public sealed class CameraCalibration
    {
        public string schema_version = SchemaVersion;
        public string camera_id = "XR_CAMERA_ID_RGB_LEFT_PICO";
        public string camera_model = "XR_CAMERA_MODEL_PINHOLE_PICO";
        public string pixel_format = "RGBA_8888 before MP4 encoding";
        public string image_transform = "SDK raw buffer row order; no application crop, flip or overlay";
        public int width;
        public int height;
        public string intrinsics_result;
        public bool intrinsics_valid;
        public float fx, fy, cx, cy;
        public float[] K_row_major;
        public string distortion_status = "coefficients not exposed by this SDK API; not assumed zero";
        public string extrinsics_result;
        public bool extrinsics_valid;
        public Vector3 sdk_extrinsics_position;
        public Quaternion sdk_extrinsics_rotation;
        public Vector3 unity_camera_in_head_position;
        public Quaternion unity_camera_in_head_rotation;
        public string extrinsics_axis_correction = "unity_camera_in_head = sdk_extrinsics * local Rx(180 degrees); translation unchanged; PICO ToRGBCameraPose convention";
        public string extrinsics_reference = "camera pose relative to XR device/head; sdk_extrinsics fields preserve the API result after SDK handedness conversion; unity_camera_in_head additionally fixes camera-local axes and is composed with the current head pose";
        public string extrinsics_reference_url = "https://lf3-static.bytednsdoc.com/obj/eden-cn/sliheh7phbozbps/NativeSDK/3.0.0/NativeSdkSpec.html#xrGetCameraExtrinsicsPICO";
    }

    [Serializable] private sealed class CaptureEvent
    {
        public string type;
        public double t_seconds;
        public string utc;
        public int origin_epoch;
        public string detail;
    }

    private readonly string directory;
    private readonly double startMono;
    private readonly StreamWriter validityWriter, poseClockWriter, eventsWriter;
    private readonly SessionMetadata metadata;
    public EgoRosCaptureWriter Ros { get; private set; }
    public EgoEefCaptureWriter Eef { get; private set; }
    private bool disposed;
    public int OriginEpoch { get; private set; }

    public EgoCaptureDataWriter(string directory, string configPath, double startMono,
        DateTime startUtc, int width, int height, int fps, string originMode, string[] jointOrder,
        string trigger = "volume_plus")
    {
        this.directory = directory;
        this.startMono = startMono;
        CaptureConfig config = new CaptureConfig();
        string configStatus = "default (capture_config.json absent)";
        if (File.Exists(configPath))
        {
            try
            {
                config = JsonUtility.FromJson<CaptureConfig>(File.ReadAllText(configPath));
                if (config == null) throw new FormatException("Expected a JSON object");
                configStatus = "loaded";
            }
            catch (Exception e)
            {
                config = new CaptureConfig();
                configStatus = "invalid config, defaults used: " + e.Message;
                Debug.LogWarning("EgoCapture " + configStatus);
            }
        }
        metadata = new SessionMetadata {
            episode_id = Path.GetFileName(directory), started_utc = startUtc.ToString("O", C),
            start_utc_ticks = startUtc.Ticks, start_unity_monotonic_seconds = startMono,
            application_version = Application.version, application_identifier = Application.identifier,
            unity_version = Application.unityVersion, device_model = SystemInfo.deviceModel,
            device_id = SystemInfo.deviceUniqueIdentifier, operating_system = SystemInfo.operatingSystem,
            task = config, config_status = configStatus, width = width, height = height,
            requested_camera_fps = fps, tracking_origin_mode = originMode, joint_order = jointOrder,
            files = new[] { "internal.mp4", "poses.txt", "poses_fused.txt", "tracker.txt",
                "fusion_status_left.txt", "fusion_status.txt", "tracking_status.txt",
                "video_frames.txt", "pose_timestamps.txt", "joint_validity.txt", "events.jsonl",
                "camera_calibration.json", "metadata.json", "log.txt", "ros/coordinates.json",
                "ros/poses.txt", "ros/poses_fused.txt", "ros/tracker.txt",
                "ros/fusion_status_left.txt", "ros/fusion_status.txt", "ros/eef_tracking.csv",
                "ros/eef_camera.csv", "ros/eef_camera_optical.csv", "ros/camera_poses.csv", "ros/eef_coordinates.json" }
        };
        try
        {
            validityWriter = Open("joint_validity.txt");
            poseClockWriter = Open("pose_timestamps.txt");
            eventsWriter = Open("events.jsonl");
            Ros = new EgoRosCaptureWriter(directory);
            Eef = new EgoEefCaptureWriter(directory);
            validityWriter.WriteLine("# pose_idx t_ms head_position_valid head_rotation_valid head_tracking_state head_is_tracked origin_epoch left_raw_mask right_raw_mask left_fused_mask right_fused_mask left_joint_tracking_state[26] right_joint_tracking_state[26]");
            validityWriter.WriteLine("# masks are decimal uint32; bit i is OpenXR joint i; tracking_state values are unmodified Unity enum bits");
            poseClockWriter.WriteLine("# pose_idx t_ns_from_start read_start_unity_seconds read_end_unity_seconds utc_ticks origin_epoch");
            WriteJson("metadata.json", metadata);
            Event("recording_started", startMono, trigger);
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private StreamWriter Open(string name) => new StreamWriter(Path.Combine(directory, name), false,
        new UTF8Encoding(false), 65536);

    public void SetWristCalibration(EgoWristCalibrationProfile profile, string kind, string status)
    {
        metadata.recording_kind = kind;
        if (kind == "calibration") metadata.task = new CaptureConfig {
            task_id = "wrist_mount_calibration", task_description = "Dedicated bilateral wrist mount calibration video",
            notes = "30-second calibration; excluded from task episode counts"
        };
        metadata.wrist_calibration_status = status;
        metadata.wrist_calibration_id = profile?.calibration_id ?? "";
        metadata.required_calibration_samples = 900;
        if (profile != null)
        {
            WriteJson("wrist_calibration.json", profile);
            if (Array.IndexOf(metadata.files, "wrist_calibration.json") < 0)
            {
                var files = new List<string>(metadata.files); files.Add("wrist_calibration.json"); metadata.files = files.ToArray();
            }
        }
        WriteJson("metadata.json", metadata);
    }

    public void SaveCameraCalibration(CameraCalibration calibration)
    {
        Pose sdkPose = new Pose(calibration.sdk_extrinsics_position, calibration.sdk_extrinsics_rotation);
        calibration.extrinsics_valid = Eef.SetCameraExtrinsics(calibration.extrinsics_valid, sdkPose);
        if (calibration.extrinsics_valid)
        {
            Pose unityCamera = EgoEefCaptureWriter.SdkExtrinsicsToUnityCamera(sdkPose);
            calibration.unity_camera_in_head_position = unityCamera.position;
            calibration.unity_camera_in_head_rotation = unityCamera.rotation;
        }
        WriteJson("camera_calibration.json", calibration);
    }

    private void WriteJson(string name, object value)
    {
        string path = Path.Combine(directory, name);
        string pending = path + ".tmp";
        File.WriteAllText(pending, JsonUtility.ToJson(value, true), new UTF8Encoding(false));
        // Keep a complete pending copy if the process stops during replacement.
        File.Copy(pending, path, true);
        File.Delete(pending);
    }

    public static uint ValidMask(bool[] flags)
    {
        uint mask = 0;
        for (int i = 0; i < flags.Length; i++) if (flags[i]) mask |= 1u << i;
        return mask;
    }

    public void WritePose(int index, long tMs, double readStart, double readEnd, long utcTicks,
        bool headPositionValid, bool headRotationValid, int headTrackingState, bool headTracked,
        bool[] left, bool[] right, bool[] fusedLeft, bool[] fusedRight,
        int[] leftState, int[] rightState)
    {
        long relativeNs = (long)Math.Round((readStart - startMono) * 1e9);
        poseClockWriter.WriteLine(index + " " + relativeNs + " " + readStart.ToString("R", C) +
            " " + readEnd.ToString("R", C) + " " + utcTicks + " " + OriginEpoch);
        var row = new StringBuilder(512);
        row.Append(index).Append(' ').Append(tMs).Append(' ').Append(headPositionValid ? 1 : 0)
            .Append(' ').Append(headRotationValid ? 1 : 0).Append(' ').Append(headTrackingState)
            .Append(' ').Append(headTracked ? 1 : 0).Append(' ').Append(OriginEpoch)
            .Append(' ').Append(ValidMask(left)).Append(' ').Append(ValidMask(right))
            .Append(' ').Append(ValidMask(fusedLeft)).Append(' ').Append(ValidMask(fusedRight));
        foreach (int state in leftState) row.Append(' ').Append(state);
        foreach (int state in rightState) row.Append(' ').Append(state);
        validityWriter.WriteLine(row);
    }

    public void Event(string type, double mono, string detail)
    {
        if (disposed) return;
        eventsWriter.WriteLine(JsonUtility.ToJson(new CaptureEvent {
            type = type, t_seconds = mono - startMono, utc = DateTime.UtcNow.ToString("O", C),
            origin_epoch = OriginEpoch, detail = detail
        }));
        eventsWriter.Flush();
    }

    public void OriginChanged(double mono, string mode)
    {
        OriginEpoch++;
        Event("tracking_origin_changed", mono, mode);
    }

    public void Flush()
    {
        validityWriter?.Flush(); poseClockWriter?.Flush(); eventsWriter?.Flush();
        Ros?.Flush();
        Eef?.Flush();
    }

    public void Complete(string reason, double endMono, DateTime endUtc, int poses, int videos,
        long leftId, long rightId, int leftFused, int rightFused, string videoStatus, string error)
    {
        metadata.stop_reason = reason;
        metadata.session_state = (reason == "volume_minus" || reason == "mac_stop" || reason == "calibration_complete") && videoStatus == "saved" &&
            videos > 0 && poses > 0 && string.IsNullOrEmpty(error) ? "complete" : "incomplete";
        metadata.ended_utc = endUtc.ToString("O", C);
        metadata.duration_seconds = endMono - startMono;
        metadata.pose_frames = poses; metadata.video_frames = videos;
        metadata.left_tracker_id = leftId; metadata.right_tracker_id = rightId;
        metadata.left_fused_frames = leftFused; metadata.right_fused_frames = rightFused;
        metadata.tracking_origin_changes = OriginEpoch;
        metadata.video_status = videoStatus; metadata.video_error = error;
        WriteJson("metadata.json", metadata);
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        validityWriter?.Dispose(); poseClockWriter?.Dispose(); eventsWriter?.Dispose();
        Ros?.Dispose();
        Eef?.Dispose();
    }
}
