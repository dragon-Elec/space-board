#!/usr/bin/env python3

import os
import subprocess
import json
import sys
import shutil
import re

def check_dependencies():
    if not shutil.which("ffprobe"):
        print("❌ Error: 'ffprobe' is not installed. Install it via: sudo apt install ffmpeg")
        sys.exit(1)

def get_folder_path():
    """Opens a Native GNOME file picker."""
    try:
        result = subprocess.run(
            ["zenity", "--file-selection", "--directory", "--title=Select Video Folder"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        path = result.stdout.strip()
        if not path:
            sys.exit(0)
        return path
    except FileNotFoundError:
        return input("Enter folder path: ").strip()

def get_media_info(file_path):
    """
    Probes the file.
    We ask for packet data only if needed, but start with standard streams.
    """
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        "-select_streams", "v:0",
        file_path
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return json.loads(result.stdout)
    except Exception:
        return None

def analyze_physics(data):
    """
    Judges file based on Bitrate Physics and Codec.
    Ignores Metadata Tags entirely for HEVC.
    """
    if not data or 'streams' not in data or not data['streams']:
        return "Unknown", "No Stream"

    stream = data['streams'][0]
    codec = stream.get('codec_name', 'unknown')
    
    # --- CHECK 1: The Codec Hard Limit ---
    if codec == 'av1':
        return "Encoded 📦", "AV1 Codec"

    # --- CHECK 2: The CRF "N/A" Signature ---
    # CRF encodings often fail to write a specific 'bit_rate' to the stream header
    # because the bitrate is variable and unknown at container creation.
    # Cameras usually write a hard target (e.g. 45000000).
    
    try:
        bitrate_str = stream.get('bit_rate', 'N/A')
        
        # If bitrate is literally missing or "N/A", it's almost certainly CRF (Encoded)
        if bitrate_str == 'N/A':
            return "Encoded 📦", "Variable Bitrate (CRF)"
        
        bitrate = int(bitrate_str)
        
    except (ValueError, TypeError):
        # If we can't parse the bitrate, assume it's complex/variable
        return "Encoded 📦", "Bitrate Data Missing"

    # --- CHECK 3: The Bitrate Threshold (The Physics Check) ---
    # Camera HEVC is usually > 25 Mbps (25,000,000)
    # Encoded HEVC CRF is usually < 15 Mbps (15,000,000)
    # This ignores what the tags say and looks at the data weight.
    
    mbps = bitrate / 1_000_000
    
    if mbps > 25:
        return "Camera 🎥", f"High Bitrate ({mbps:.1f} Mbps)"
    elif mbps < 18:
        return "Encoded 📦", f"Compressed ({mbps:.1f} Mbps)"
    else:
        # The Grey Zone (18-25 Mbps)
        # Here we fall back to looking for x265 params in the raw side data
        # (NOT the exif tags, but the stream side data)
        side_data = str(stream.get('side_data_list', [])) + str(stream.get('tags', {}))
        if 'crf' in side_data or 'x265' in side_data:
             return "Encoded 📦", "x265 Sig Found"
        
        return "Ambiguous ❓", f"Med Bitrate ({mbps:.1f} Mbps)"

def main():
    check_dependencies()
    target_dir = get_folder_path()
    
    print(f"\n📂 Scanning: {target_dir}")
    print(f"{'Filename':<40} | {'Codec':<8} | {'Type':<12} | {'Reason'}")
    print("-" * 95)

    video_exts = ('.mp4', '.mkv', '.mov', '.avi', '.webm')

    try:
        files = sorted([f for f in os.listdir(target_dir) if f.lower().endswith(video_exts)])
    except OSError as e:
        print(f"❌ Error: {e}")
        sys.exit(1)

    for filename in files:
        full_path = os.path.join(target_dir, filename)
        if not os.path.isfile(full_path): continue

        info = get_media_info(full_path)
        
        if info:
            codec = info['streams'][0].get('codec_name', 'N/A')
            status, reason = analyze_physics(info)
            
            # Formatting
            d_name = (filename[:37] + '..') if len(filename) > 37 else filename
            print(f"{d_name:<40} | {codec:<8} | {status:<12} | {reason}")
        else:
            print(f"{filename:<40} | {'ERR':<8} | {'Error':<12} | Probe Failed")

if __name__ == "__main__":
    main()