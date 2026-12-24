using System;
using System.IO;
using UnityEngine;

[Serializable] public sealed class EgoWristMountCalibration
{
    public long tracker_id;
    public Vector3 offset;
    public Quaternion rotation;
    public int samples, observed_samples;
    public double span_seconds;
    public float residual_position_p95_m, residual_rotation_p95_deg;
    public bool Valid => tracker_id > 0 && samples >= 900 && span_seconds >= 15 &&
        Finite(offset.x) && Finite(offset.y) && Finite(offset.z) && offset.magnitude <= 0.20f &&
        Finite(rotation.x) && Finite(rotation.y) && Finite(rotation.z) && Finite(rotation.w) &&
        Quaternion.Dot(rotation, rotation) > 0.9f && Quaternion.Dot(rotation, rotation) < 1.1f;
    private static bool Finite(float x) => !float.IsNaN(x) && !float.IsInfinity(x);
}

[Serializable] public sealed class EgoWristCalibrationProfile
{
    public string schema_version = "pico_wrist_mount/1.0";
    public string calibration_id, created_utc, device_id, source_episode;
    public string coordinate_system = "Tracker-local rigid mount; Unity SDK axes; meters; quaternion xyzw";
    public string tracker_identity_policy = "SDK IDs; optical one-to-one wrist pairing is rechecked after application launch or reconnection";
    public EgoWristMountCalibration left, right;
    public bool Valid => schema_version == "pico_wrist_mount/1.0" && !string.IsNullOrEmpty(calibration_id) &&
        left != null && right != null && left.Valid && right.Valid && left.tracker_id != right.tracker_id;

    public static EgoWristCalibrationProfile Load(string path, string device)
    {
        foreach (string candidate in new[] { path, path + ".previous" })
        {
            if (!File.Exists(candidate)) continue;
            try
            {
                var value = JsonUtility.FromJson<EgoWristCalibrationProfile>(File.ReadAllText(candidate));
                if (value != null && value.Valid && value.device_id == device) return value;
            }
            catch (Exception e) { Debug.LogWarning("EgoCapture calibration load: " + e.Message); }
        }
        return null;
    }

    public void Save(string path)
    {
        if (!Valid) throw new InvalidOperationException("Incomplete bilateral wrist calibration");
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        string pending = path + ".pending";
        File.WriteAllText(pending, JsonUtility.ToJson(this, true));
        if (File.Exists(path)) File.Copy(path, path + ".previous", true);
        if (File.Exists(path)) File.Delete(path);
        File.Move(pending, path);
    }
}
