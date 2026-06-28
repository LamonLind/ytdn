from flask import Flask, render_template, request, jsonify, send_file
import subprocess
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timedelta
from werkzeug.utils import secure_filename
import glob
import shutil
import re
import time
import mimetypes
from urllib.parse import urlparse, parse_qs, urlunparse
import requests
import trabox

app = Flask(__name__)

# Store download progress and file information
download_progress = {}
crop_preview_assets = {}

# Configure cookies folder
COOKIES_FOLDER = 'cookies'
app.config['COOKIES_FOLDER'] = COOKIES_FOLDER

# Create cookies directory
os.makedirs(COOKIES_FOLDER, exist_ok=True)

# Create downloads directory
DOWNLOADS_DIR = 'downloads'
os.makedirs(DOWNLOADS_DIR, exist_ok=True)

# Path to yt-dlp executable
YT_DLP_PATH = '/usr/local/bin/yt-dlp'

# Try to find yt-dlp if not at default location
if not os.path.exists(YT_DLP_PATH):
    import shutil
    yt_dlp_path = shutil.which('yt-dlp')
    if yt_dlp_path:
        YT_DLP_PATH = yt_dlp_path

FASTSTART_ARGS = ['-movflags', '+faststart']
MP4_SAFE_ARGS = ['-c:v', 'libx264', '-profile:v', 'high', '-level', '4.0', '-c:a', 'aac', '-b:a', '192k', '-ac', '2', '-pix_fmt', 'yuv420p']
PLATFORMS_REQUIRE_H264 = {'facebook', 'instagram'}
def platform_requires_h264(platform):
    return platform in PLATFORMS_REQUIRE_H264
ALLOWED_MIME_TYPES = {
    'mp4': 'video/mp4',
    'mkv': 'video/x-matroska',
    'mov': 'video/quicktime',
    'webm': 'video/webm',
    'flv': 'video/x-flv',
    '3gp': 'video/3gpp',
    'avi': 'video/x-msvideo',
    'mp3': 'audio/mpeg',
    'm4a': 'audio/mp4',
    'flac': 'audio/flac',
    'wav': 'audio/wav',
    'ogg': 'audio/ogg',
    'aac': 'audio/aac',
    'opus': 'audio/opus',
    'wma': 'audio/x-ms-wma'
}

def parse_cookie_file(cookiefile):
    cookies = {}
    if not cookiefile or not os.path.exists(cookiefile):
        return cookies
    with open(cookiefile, 'r') as fp:
        for line in fp:
            if line.startswith('#') or not line.strip():
                continue
            line_fields = line.strip().split('\t')
            if len(line_fields) >= 7:
                cookies[line_fields[5]] = line_fields[6]
    return cookies

def get_terabox_file_info(url, cookiefile):
    info = trabox.get_file_info(url, cookiefile=cookiefile)
    if not info:
        return None
    if not info.get('filename'):
        info['filename'] = 'terabox_file'
    return info

def get_platform_from_url(url):
    """Detect which platform the URL is from"""
    parsed = urlparse(url)
    host = (parsed.hostname or parsed.netloc or url).lower().split(':')[0]
    if host.startswith('www.'):
        host = host[4:]
    if host in ('youtube.com', 'youtu.be') or host.endswith('.youtube.com'):
        return 'youtube'
    elif host == 'facebook.com' or host.endswith('.facebook.com'):
        return 'facebook'
    elif host == 'instagram.com' or host.endswith('.instagram.com'):
        return 'instagram'
    elif host in ('terabox.com', 'teraboxapp.com', 'nephobox.com') or host.endswith('.terabox.com') or host.endswith('.teraboxapp.com') or host.endswith('.nephobox.com'):
        return 'terabox'
    elif host == 'tiktok.com' or host.endswith('.tiktok.com'):
        return 'tiktok'
    elif host in ('twitter.com', 'x.com') or host.endswith('.twitter.com') or host.endswith('.x.com'):
        return 'twitter'
    elif host == 'vimeo.com' or host.endswith('.vimeo.com'):
        return 'vimeo'
    elif host == 'dailymotion.com' or host.endswith('.dailymotion.com'):
        return 'dailymotion'
    else:
        return 'all'

def get_cookie_file_for_url(url):
    """Get the appropriate cookie file for the given URL"""
    platform = get_platform_from_url(url)
    
    # Check if platform-specific cookie file exists
    platform_cookie = os.path.join(COOKIES_FOLDER, f"{platform}.txt")
    if os.path.exists(platform_cookie):
        return f"{platform}.txt"
    
    # Fall back to all.txt if it exists
    all_cookie = os.path.join(COOKIES_FOLDER, "all.txt")
    if os.path.exists(all_cookie):
        return "all.txt"
    
    # No cookie file available
    return None

class ProgressHook:
    def __init__(self, download_id):
        self.download_id = download_id
    
    def hook(self, d):
        if d['status'] == 'downloading':
            percent = d.get('_percent_str', '0%')
            speed = d.get('_speed_str', 'N/A')
            download_progress[self.download_id] = {
                'status': 'downloading',
                'percent': percent,
                'speed': speed
            }
        elif d['status'] == 'finished':
            download_progress[self.download_id] = {
                'status': 'processing',
                'message': 'Download completed, processing file...'
            }

def sanitize_filename(filename, max_length=100):
    """Sanitize filename and limit its length more aggressively"""
    if not filename:
        return "video"
    
    # Remove invalid characters
    filename = re.sub(r'[<>:"/\\|?*]', '', filename)
    
    # Remove emojis and special characters (keep basic alphanumeric, spaces, hyphens, underscores)
    filename = re.sub(r'[^\w\s\-_\.]', '', filename)
    
    # Replace multiple spaces with single space
    filename = re.sub(r'\s+', ' ', filename)
    
    # Trim leading/trailing spaces
    filename = filename.strip()
    
    # Replace spaces with underscores
    filename = filename.replace(' ', '_')
    
    # If filename is still too long, truncate it
    if len(filename) > max_length:
        # Keep extension if present
        name, ext = os.path.splitext(filename)
        # Truncate the name part
        truncated_name = name[:max_length - len(ext)]
        filename = truncated_name + ext
    
    return filename

def get_safe_filename(title, format_type, format_ext, max_length=150):
    """Generate a safe filename with proper extension"""
    if not title:
        title = "video"
    
    # Basic sanitization
    safe_title = re.sub(r'[<>:"/\\|?*]', '', title)
    safe_title = re.sub(r'[^\w\s\-_\.]', '', safe_title)
    safe_title = safe_title.replace(' ', '_')[:100]
    
    # Set proper extension based on format type and requested format
    if format_type == 'audio':
        if format_ext in ['mp3', 'flac', 'm4a', 'wav', 'ogg', 'aac', 'wma', 'opus']:
            extension = format_ext
        else:
            extension = 'm4a'  # Default audio format
    else:
        if format_ext in ['mp4', 'mkv', 'webm', 'avi', 'mov', 'flv', '3gp']:
            extension = format_ext
        else:
            extension = 'mp4'  # Default video format
    
    filename = f"{safe_title}.{extension}"
    
    # Final length check
    if len(filename) > max_length:
        name_part = safe_title[:max_length - len(extension) - 1]
        filename = f"{name_part}.{extension}"
    
    return filename

def get_format_sort_for_platform(platform):
    if platform_requires_h264(platform):
        return ['vcodec:avc1', 'acodec:aac', 'ext:mp4:m4a', 'proto:https', 'res', 'fps']
    return None

def needs_h264_conversion(platform, format_type):
    return platform_requires_h264(platform) and format_type != 'audio'

def get_mime_type(file_path):
    ext = os.path.splitext(file_path)[1].lower().lstrip('.')
    return ALLOWED_MIME_TYPES.get(ext) or (mimetypes.guess_type(file_path)[0] or 'application/octet-stream')

def is_valid_download_id(download_id):
    return bool(re.fullmatch(r'[a-f0-9\-]{32,36}', str(download_id)))

def normalize_download_id(download_id):
    normalized = str(download_id or '').strip().lower()
    if not is_valid_download_id(normalized):
        raise ValueError('Invalid file id')
    return normalized

def check_ffmpeg():
    """Check if ffmpeg is available"""
    try:
        result = subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True, timeout=5)
        return result.returncode == 0
    except (subprocess.SubprocessError, FileNotFoundError):
        return False

def parse_time_value(value):
    if value is None:
        raise ValueError('Time value is required')
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise ValueError('Time value is required')
        if ':' in text:
            parts = text.split(':')
            if len(parts) > 3:
                raise ValueError('Invalid time format')
            total = 0.0
            for part in parts:
                if not part.strip():
                    raise ValueError('Invalid time format')
                total = total * 60 + float(part)
            seconds = total
        else:
            seconds = float(text)
    if seconds < 0:
        raise ValueError('Time cannot be negative')
    return seconds

def get_media_info(file_path):
    probe_cmd = [
        'ffprobe', '-v', 'error',
        '-show_entries', 'format=duration',
        '-show_streams',
        '-of', 'json',
        file_path
    ]
    result = subprocess.run(probe_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError('Unable to inspect media file')
    payload = json.loads(result.stdout or '{}')
    streams = payload.get('streams') or []
    has_video = any(stream.get('codec_type') == 'video' for stream in streams)
    has_audio = any(stream.get('codec_type') == 'audio' for stream in streams)
    duration = payload.get('format', {}).get('duration')
    try:
        duration = float(duration) if duration is not None else 0.0
    except (TypeError, ValueError):
        duration = 0.0
    return {
        'duration': max(duration, 0.0),
        'has_video': has_video,
        'has_audio': has_audio
    }

def ensure_crop_preview_assets(download_id, file_path, media_info):
    safe_download_id = normalize_download_id(download_id)
    preview_root = os.path.join('/tmp', 'ytdn_crop_preview')
    os.makedirs(preview_root, exist_ok=True)
    existing_assets = crop_preview_assets.get(safe_download_id) or {}
    preview_dir = existing_assets.get('dir')
    if not preview_dir or not os.path.isdir(preview_dir):
        preview_dir = tempfile.mkdtemp(prefix='crop_preview_', dir=preview_root)

    poster_path = os.path.join(preview_dir, 'poster.jpg')
    preview_stream_path = os.path.join(preview_dir, 'preview.mp4')
    waveform_path = os.path.join(preview_dir, 'waveform.png')

    if media_info.get('has_video'):
        if not os.path.exists(poster_path):
            subprocess.run([
                'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                '-ss', '00:00:01', '-i', file_path, '-frames:v', '1',
                '-vf', 'scale=960:-2',
                poster_path
            ], capture_output=True, text=True)
        if not os.path.exists(preview_stream_path):
            preview_duration = min(max(media_info.get('duration', 0.0), 1.0), 180.0)
            subprocess.run([
                'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                '-i', file_path, '-t', f'{preview_duration:.3f}',
                '-vf', 'scale=640:-2',
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '34',
                '-c:a', 'aac', '-b:a', '96k',
                '-movflags', '+faststart',
                preview_stream_path
            ], capture_output=True, text=True)
    elif media_info.get('has_audio') and not os.path.exists(waveform_path):
        subprocess.run([
            'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
            '-i', file_path,
            '-filter_complex', 'aformat=channel_layouts=mono,showwavespic=s=1280x220:colors=667eea',
            '-frames:v', '1',
            waveform_path
        ], capture_output=True, text=True)

    crop_preview_assets[safe_download_id] = {
        'dir': preview_dir,
        'poster': poster_path if os.path.exists(poster_path) else None,
        'preview_stream': preview_stream_path if os.path.exists(preview_stream_path) else None,
        'waveform': waveform_path if os.path.exists(waveform_path) else None
    }
    return crop_preview_assets[safe_download_id]

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/get_formats', methods=['POST'])
def get_formats():
    try:
        data = request.json
        url = data.get('url')
        
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        
        # Get appropriate cookie file for this URL
        cookies_file = get_cookie_file_for_url(url)
        platform = get_platform_from_url(url)
        if platform == 'terabox' and not cookies_file:
            return jsonify({'error': 'TeraBox downloads require a valid cookies file in the cookies directory'}), 400

        if platform == 'terabox':
            cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file)
            info = get_terabox_file_info(url, cookies_path)
            if not info:
                return jsonify({'error': 'Could not extract TeraBox file information'}), 400
            ext = os.path.splitext(info['filename'])[1].lstrip('.')
            if not ext:
                ext = 'mp4'
            video_formats = [{
                'format_id': 'terabox_direct',
                'ext': ext,
                'filesize_approx': info.get('size'),
                'format_note': 'Direct download',
                'quality': 0
            }]
            return jsonify({
                'title': info.get('filename', 'TeraBox File'),
                'duration': None,
                'uploader': 'TeraBox',
                'video_formats': video_formats,
                'audio_formats': [],
                'thumbnail': None,
                'view_count': None,
                'description': ''
            })
        
        # Use yt-dlp command line to get formats
        cmd = [YT_DLP_PATH, '-J', '--flat-playlist', '--no-warnings']
        
        # Add cookies if available
        if cookies_file:
            cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file)
            if os.path.exists(cookies_path):
                cmd.extend(['--cookies', cookies_path])
        
        cmd.append(url)
        
        # Run yt-dlp to get video info
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        
        if result.returncode != 0:
            error_msg = result.stderr
            if "Private video" in error_msg:
                error_msg = "This video is private. Try using a cookies file to access it."
            elif "Video unavailable" in error_msg:
                error_msg = "This video is unavailable or has been removed."
            elif "Sign in to confirm your age" in error_msg:
                error_msg = "Age-restricted content. Please use a cookies file from a logged-in session."
            return jsonify({'error': f'Extraction failed: {error_msg}'}), 400
        
        # Parse the JSON output
        info = json.loads(result.stdout)
        
        # If it's a playlist, get the first entry
        if 'entries' in info and info['entries']:
            info = info['entries'][0]
        
        # Now get detailed format information
        formats_cmd = [YT_DLP_PATH, '-J', '--no-warnings']
        if cookies_file:
            cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file)
            if os.path.exists(cookies_path):
                formats_cmd.extend(['--cookies', cookies_path])
        formats_cmd.append(url)
        
        formats_result = subprocess.run(formats_cmd, capture_output=True, text=True, timeout=30)
        
        if formats_result.returncode == 0:
            detailed_info = json.loads(formats_result.stdout)
            if 'entries' in detailed_info and detailed_info['entries']:
                detailed_info = detailed_info['entries'][0]
            info = detailed_info
        
        # Organize formats
        video_formats = []
        audio_formats = []
        
        if 'formats' in info:
            for fmt in info['formats']:
                # Skip formats without proper IDs
                if not fmt.get('format_id'):
                    continue
                
                format_info = {
                    'format_id': fmt['format_id'],
                    'ext': fmt.get('ext', ''),
                    'filesize_approx': fmt.get('filesize_approx') or fmt.get('filesize'),
                    'format_note': fmt.get('format_note', ''),
                    'quality': fmt.get('quality', 0)
                }
                
                # Check if it's a video format (has video codec and height)
                if fmt.get('vcodec') != 'none' and fmt.get('height'):
                    format_info.update({
                        'height': fmt.get('height'),
                        'width': fmt.get('width'),
                        'fps': fmt.get('fps'),
                        'vcodec': fmt.get('vcodec'),
                        'acodec': fmt.get('acodec', 'none')
                    })
                    video_formats.append(format_info)
                
                # Check if it's an audio format (has audio codec but no video)
                elif fmt.get('acodec') != 'none' and fmt.get('vcodec') == 'none':
                    format_info.update({
                        'acodec': fmt.get('acodec'),
                        'abr': fmt.get('abr'),  # Audio bitrate
                        'asr': fmt.get('asr')   # Audio sample rate
                    })
                    audio_formats.append(format_info)
        
        # Sort video formats by quality (height) descending
        video_formats.sort(key=lambda x: (x.get('height', 0), x.get('fps', 0)), reverse=True)
        
        # Sort audio formats by bitrate descending
        audio_formats.sort(key=lambda x: x.get('abr', 0), reverse=True)
        
        # If no separate audio formats found, create some basic options
        if not audio_formats and video_formats:
            audio_formats = [
                {
                    'format_id': 'bestaudio',
                    'ext': 'best',
                    'format_note': 'Best Available Audio',
                    'abr': None,
                    'acodec': 'best'
                }
            ]
        
        return jsonify({
            'title': info.get('title', 'Unknown'),
            'duration': info.get('duration'),
            'uploader': info.get('uploader'),
            'video_formats': video_formats[:30],  # Limit to top 30 formats
            'audio_formats': audio_formats[:15],  # Limit to top 15 formats
            'thumbnail': info.get('thumbnail'),
            'view_count': info.get('view_count'),
            'description': info.get('description', '')[:500] if info.get('description') else ''
        })
        
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'Request timed out'}), 400
    except json.JSONDecodeError as e:
        return jsonify({'error': f'Failed to parse video info: {str(e)}'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/download', methods=['POST'])
def download_video():
    try:
        data = request.json
        url = data.get('url')
        format_type = data.get('format_type')  # 'video' or 'audio'
        format_id = data.get('format_id')  # The specific format ID selected by user
        output_format = data.get('output_format') or data.get('format') or 'mp4'  # Final output format
        
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        
        if not format_id:
            return jsonify({'error': 'Format ID is required'}), 400
        
        # Get appropriate cookie file for this URL
        cookies_file = get_cookie_file_for_url(url)
        platform = get_platform_from_url(url)
        if platform == 'terabox' and not cookies_file:
            return jsonify({'error': 'TeraBox downloads need a cookies file in the cookies directory'}), 400
        print(f"Using cookie file: {cookies_file} for URL: {url}")
        
        download_id = str(uuid.uuid4())
        
        # Start download in background
        thread = threading.Thread(
            target=perform_download,
            args=(download_id, url, format_type, format_id, output_format, cookies_file)
        )
        thread.start()
        
        return jsonify({
            'download_id': download_id,
            'message': 'Download started'
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def perform_download(download_id, url, format_type, format_id, output_format, cookies_file):
    """Perform the actual download with improved error handling"""
    # Use a shorter temp directory
    temp_dir = tempfile.mkdtemp(dir='/tmp')
    try:
        platform = get_platform_from_url(url)
        
        # Check ffmpeg availability for video downloads
        if format_type == 'video' and not check_ffmpeg():
            download_progress[download_id] = {
                'status': 'error',
                'error': 'ffmpeg is not installed. Please install ffmpeg to download videos. For audio-only downloads, select audio format.'
            }
            shutil.rmtree(temp_dir, ignore_errors=True)
            return
        
        if needs_h264_conversion(platform, format_type) and output_format != 'mp4':
            output_format = 'mp4'
            print(f"Forcing MP4 output for {platform} to maintain playback compatibility")
        
        if platform == 'terabox':
            cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file) if cookies_file else None
            info = get_terabox_file_info(url, cookies_path)
            if not info or not info.get('direct_link'):
                download_progress[download_id] = {
                    'status': 'error',
                    'error': 'Unable to fetch TeraBox download link'
                }
                shutil.rmtree(temp_dir, ignore_errors=True)
                return
            
            session = requests.Session()
            if info.get('cookies'):
                session.cookies.update(info['cookies'])
            headers = info.get('headers') or {}
            headers.setdefault('Referer', url)
            response = session.get(info['direct_link'], headers=headers, stream=True)
            if response.status_code != 200:
                download_progress[download_id] = {
                    'status': 'error',
                    'error': 'Failed to download TeraBox file'
                }
                shutil.rmtree(temp_dir, ignore_errors=True)
                return
            
            original_name = info.get('filename') or 'terabox_file'
            safe_filename = sanitize_filename(original_name)
            temp_file_path = os.path.join(temp_dir, safe_filename)
            total = int(response.headers.get('content-length') or 0)
            downloaded = 0
            start_time = time.time()
            with open(temp_file_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=1024 * 64):
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    percent = f"{(downloaded / total * 100):.1f}%" if total else '...'
                    speed = ''
                    elapsed = time.time() - start_time
                    if elapsed > 0:
                        speed_val = downloaded / elapsed
                        if speed_val >= 1024 * 1024:
                            speed = f"{speed_val / (1024 * 1024):.2f}MB/s"
                        elif speed_val >= 1024:
                            speed = f"{speed_val / 1024:.2f}KB/s"
                    download_progress[download_id] = {
                        'status': 'downloading',
                        'percent': percent,
                        'speed': speed
                    }
            
            target_path = os.path.join(DOWNLOADS_DIR, safe_filename)
            if os.path.exists(target_path):
                name, ext = os.path.splitext(safe_filename)
                counter = 1
                while os.path.exists(target_path):
                    target_path = os.path.join(DOWNLOADS_DIR, f"{name}_{download_id}_{counter}{ext}")
                    counter += 1
            
            moved = False
            try:
                shutil.move(temp_file_path, target_path)
                safe_filename = os.path.basename(target_path)
                moved = True
            except (OSError, shutil.Error):
                target_path = temp_file_path
                safe_filename = os.path.basename(temp_file_path)
            
            if moved and temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)
                temp_dir = None
            
            download_progress[download_id] = {
                'status': 'finished',
                'filename': safe_filename,
                'file_path': target_path,
                'temp_dir': temp_dir,
                'format_id': format_id,
                'completed_at': time.time()
            }
            return
        
        # Build output template
        output_template = os.path.join(temp_dir, f'dl_{download_id[:8]}.%(ext)s')
        
        # Build yt-dlp command
        cmd = [YT_DLP_PATH]
        
        # Add output template
        cmd.extend(['-o', output_template])
        
        # SIMPLIFIED FORMAT SELECTION - More reliable
        if format_type == 'audio':
            if format_id == 'bestaudio':
                cmd.extend(['-f', 'bestaudio/best'])
            else:
                cmd.extend(['-f', format_id])
            
            # Add audio extraction if needed
            if output_format in ['mp3', 'flac', 'm4a', 'wav', 'ogg', 'aac', 'wma', 'opus']:
                cmd.extend(['-x', '--audio-format', output_format, '--audio-quality', '192K'])
        else:
            # SIMPLIFIED VIDEO DOWNLOAD - More reliable approach
            if format_id and format_id != 'best':
                # Use specific format if provided
                if '+' in format_id:
                    # Already a combined format
                    cmd.extend(['-f', format_id])
                else:
                    # Try to get best quality with audio
                    cmd.extend(['-f', f'{format_id}+bestaudio/best'])
            else:
                # Default to best quality with MP4 preference
                if output_format == 'mp4':
                    cmd.extend(['-f', 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best'])
                else:
                    cmd.extend(['-f', 'bestvideo+bestaudio/best'])
            
            # Add recode if needed
            if output_format in ['mp4', 'mkv', 'avi', 'mov', 'webm', 'flv', '3gp']:
                cmd.extend(['--recode-video', output_format])
        
        # Add cookies if available
        if cookies_file:
            cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file)
            if os.path.exists(cookies_path):
                cmd.extend(['--cookies', cookies_path])
                print(f"Using cookies from: {cookies_path}")
        
        # Add essential options
        cmd.extend([
            '--no-warnings',
            '--no-progress',
            '--embed-metadata',
            '--add-metadata'
        ])
        
        # Add user agent
        cmd.extend(['--user-agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'])
        
        # Add retries
        cmd.extend(['--retries', '5', '--fragment-retries', '5', '--sleep-interval', '2'])
        
        # Add merge output format - only if not recoding
        if format_type == 'video' and output_format not in ['mp4', 'mkv', 'avi', 'mov', 'webm', 'flv', '3gp']:
            cmd.extend(['--merge-output-format', output_format])
        
        # Add URL
        cmd.append(url)
        
        print(f"Running command: {' '.join(cmd)}")
        
        # Run yt-dlp as subprocess
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1
        )
        
        # Monitor progress from stderr
        stderr_output = []
        while True:
            line = process.stderr.readline()
            if not line and process.poll() is not None:
                break
            
            stderr_output.append(line)
            
            # Parse progress from yt-dlp output
            if '[download]' in line and '%' in line:
                # Extract percentage
                percent_match = re.search(r'(\d+\.?\d*)%', line)
                speed_match = re.search(r'at\s+([\d\.]+\s*[KM]?B/s)', line)
                
                if percent_match:
                    percent = f"{percent_match.group(1)}%"
                    speed = speed_match.group(1) if speed_match else 'N/A'
                    download_progress[download_id] = {
                        'status': 'downloading',
                        'percent': percent,
                        'speed': speed
                    }
            elif 'ERROR' in line:
                print(f"Error line: {line.strip()}")
        
        # Check return code
        if process.returncode != 0:
            error_output = ''.join(stderr_output)[-1000:]  # Last 1000 chars
            print(f"Download failed with return code {process.returncode}")
            print(f"Error output: {error_output}")
            
            # Provide more helpful error messages
            if "ffmpeg" in error_output.lower() and ("not found" in error_output.lower() or "not installed" in error_output.lower()):
                error_msg = "ffmpeg is not installed or not in PATH. Please install ffmpeg to merge video and audio streams."
            elif "requested format" in error_output.lower():
                error_msg = "The selected format is not available. Try a different format."
            elif "private" in error_output.lower():
                error_msg = "This video is private. Please use cookies from an authenticated session."
            elif "age" in error_output.lower() and "restricted" in error_output.lower():
                error_msg = "This content is age-restricted. Please use cookies from a logged-in account."
            else:
                error_msg = f'Download failed: {error_output[:300]}'
            
            download_progress[download_id] = {
                'status': 'error',
                'error': error_msg
            }
            shutil.rmtree(temp_dir, ignore_errors=True)
            return
        
        # Wait for any post-processing to complete
        time.sleep(2)
        
        # Find the downloaded file
        files = [f for f in os.listdir(temp_dir) if os.path.isfile(os.path.join(temp_dir, f))]
        
        # Also check for files with extension matching output_format
        if files:
            # Sort by modification time to get the latest file
            files.sort(key=lambda x: os.path.getmtime(os.path.join(temp_dir, x)), reverse=True)
            
            # Get title for filename
            title = "video"
            info_cmd = [YT_DLP_PATH, '-J', '--no-warnings', '--playlist-items', '1']
            if cookies_file:
                cookies_path = os.path.join(app.config['COOKIES_FOLDER'], cookies_file)
                if os.path.exists(cookies_path):
                    info_cmd.extend(['--cookies', cookies_path])
            info_cmd.append(url)
            
            try:
                info_result = subprocess.run(info_cmd, capture_output=True, text=True, timeout=10)
                if info_result.returncode == 0:
                    info = json.loads(info_result.stdout)
                    if 'entries' in info and info['entries']:
                        info = info['entries'][0]
                    title = info.get('title', 'video')
            except:
                pass
            
            downloaded_file = files[0]
            original_file_path = os.path.join(temp_dir, downloaded_file)
            safe_filename = get_safe_filename(title, format_type, output_format)
            final_file_path = os.path.join(temp_dir, safe_filename)
            
            # Rename to the proper filename
            if os.path.exists(original_file_path):
                try:
                    if original_file_path != final_file_path:
                        os.rename(original_file_path, final_file_path)
                except OSError:
                    # If rename fails, just use the original file
                    final_file_path = original_file_path
                    safe_filename = downloaded_file
                
                # Verify the file exists and is accessible
                if os.path.exists(final_file_path) and os.path.getsize(final_file_path) > 0:
                    target_path = os.path.join(DOWNLOADS_DIR, safe_filename)
                    if os.path.exists(target_path):
                        name, ext = os.path.splitext(safe_filename)
                        counter = 1
                        while os.path.exists(target_path):
                            target_path = os.path.join(DOWNLOADS_DIR, f"{name}_{download_id}_{counter}{ext}")
                            counter += 1
                    target_name = os.path.basename(target_path)
                    moved = False
                    try:
                        shutil.move(final_file_path, target_path)
                        final_file_path = target_path
                        safe_filename = target_name
                        moved = True
                    except Exception as move_err:
                        print(f"Move failed for {final_file_path} -> {target_path}: {move_err}")
                        safe_filename = os.path.basename(final_file_path)
                    
                    if moved and temp_dir and os.path.exists(temp_dir):
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        temp_dir = None
                    
                    download_progress[download_id] = {
                        'status': 'finished',
                        'filename': safe_filename,
                        'file_path': final_file_path,
                        'temp_dir': temp_dir,
                        'format_id': format_id,
                        'completed_at': time.time()
                    }
                else:
                    download_progress[download_id] = {
                        'status': 'error',
                        'error': 'File was created but is empty or inaccessible'
                    }
            else:
                download_progress[download_id] = {
                    'status': 'error',
                    'error': 'Download completed but file not found'
                }
        else:
            download_progress[download_id] = {
                'status': 'error',
                'error': 'Download completed but no files found'
            }
            
    except subprocess.TimeoutExpired:
        download_progress[download_id] = {
            'status': 'error',
            'error': 'Download timed out'
        }
        if 'temp_dir' in locals() and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception as e:
        import traceback
        traceback.print_exc()
        download_progress[download_id] = {
            'status': 'error',
            'error': str(e)
        }
        if 'temp_dir' in locals() and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

@app.route('/progress/<download_id>')
def get_progress(download_id):
    if not is_valid_download_id(download_id):
        return jsonify({'status': 'error', 'error': 'Invalid download id'}), 400
    progress = download_progress.get(download_id, {'status': 'not_found'})
    return jsonify(progress)

@app.route('/download_file/<download_id>')
def download_file(download_id):
    try:
        if not is_valid_download_id(download_id):
            return jsonify({'error': 'Invalid download id'}), 400
        progress = download_progress.get(download_id)
        
        if not progress or progress['status'] != 'finished':
            return jsonify({'error': 'File not ready for download'}), 404
        
        file_path = progress.get('file_path')
        temp_dir = progress.get('temp_dir')
        
        if not file_path or not os.path.exists(file_path):
            return jsonify({'error': 'File not found'}), 404
        
        # Verify file is not empty
        if os.path.getsize(file_path) == 0:
            return jsonify({'error': 'File is empty'}), 404
        
        # Get filename for download
        filename = progress.get('filename', 'download')
        
        # Create response
        response = send_file(
            file_path, 
            as_attachment=True,
            download_name=filename
        )
        
        # Clean up the temporary directory after sending the file
        @response.call_on_close
        def cleanup():
            try:
                if temp_dir and os.path.exists(temp_dir):
                    shutil.rmtree(temp_dir)
                if download_id in download_progress:
                    # Don't delete immediately, mark for cleanup
                    download_progress[download_id]['temp_dir'] = None
            except Exception as cleanup_err:
                print(f"Cleanup error for {download_id}: {cleanup_err}")
        
        return response
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/play_file/<download_id>')
def play_file(download_id):
    try:
        if not is_valid_download_id(download_id):
            return jsonify({'error': 'Invalid download id'}), 400
        progress = download_progress.get(download_id)
        
        if not progress or progress.get('status') != 'finished':
            return jsonify({'error': 'File not ready for playback'}), 404
        
        file_path = progress.get('file_path')
        
        if not file_path or not os.path.exists(file_path):
            return jsonify({'error': 'File not found'}), 404
        
        mime_type = get_mime_type(file_path)
        
        return send_file(
            file_path,
            as_attachment=False,
            download_name=progress.get('filename', os.path.basename(file_path)),
            mimetype=mime_type,
            conditional=True
        )
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/crop_preview/<file_id>')
def crop_preview(file_id):
    try:
        safe_file_id = normalize_download_id(file_id)
        progress = download_progress.get(safe_file_id)
        if not progress or progress.get('status') != 'finished':
            return jsonify({'error': 'File is not ready for cropping'}), 404

        file_path = progress.get('file_path')
        if not file_path or not os.path.exists(file_path):
            return jsonify({'error': 'Source file not found'}), 404

        media_info = get_media_info(file_path)
        assets = ensure_crop_preview_assets(safe_file_id, file_path, media_info)
        return jsonify({
            'file_id': safe_file_id,
            'duration': media_info.get('duration', 0.0),
            'has_video': media_info.get('has_video', False),
            'has_audio': media_info.get('has_audio', False),
            'preview_stream_url': f'/crop_preview_stream/{safe_file_id}' if assets.get('preview_stream') else f'/play_file/{safe_file_id}',
            'poster_url': f'/crop_preview_asset/{safe_file_id}/poster' if assets.get('poster') else None,
            'waveform_url': f'/crop_preview_asset/{safe_file_id}/waveform' if assets.get('waveform') else None
        })
    except ValueError:
        return jsonify({'error': 'Invalid file id'}), 400
    except Exception:
        return jsonify({'error': 'Failed to prepare crop preview'}), 500

@app.route('/crop_preview_stream/<file_id>')
def crop_preview_stream(file_id):
    try:
        safe_file_id = normalize_download_id(file_id)
    except ValueError:
        return jsonify({'error': 'Invalid file id'}), 400
    assets = crop_preview_assets.get(safe_file_id) or {}
    preview_stream = assets.get('preview_stream')
    if preview_stream and os.path.exists(preview_stream):
        return send_file(preview_stream, as_attachment=False, mimetype='video/mp4', conditional=True)

    progress = download_progress.get(safe_file_id)
    if not progress or progress.get('status') != 'finished':
        return jsonify({'error': 'Preview stream unavailable'}), 404
    file_path = progress.get('file_path')
    if not file_path or not os.path.exists(file_path):
        return jsonify({'error': 'Preview stream unavailable'}), 404
    return send_file(file_path, as_attachment=False, mimetype=get_mime_type(file_path), conditional=True)

@app.route('/crop_preview_asset/<file_id>/<asset_type>')
def crop_preview_asset(file_id, asset_type):
    try:
        safe_file_id = normalize_download_id(file_id)
    except ValueError:
        return jsonify({'error': 'Invalid file id'}), 400
    assets = crop_preview_assets.get(safe_file_id) or {}
    key = 'poster' if asset_type == 'poster' else 'waveform' if asset_type == 'waveform' else None
    if not key:
        return jsonify({'error': 'Invalid preview asset'}), 400
    asset_path = assets.get(key)
    if not asset_path or not os.path.exists(asset_path):
        return jsonify({'error': 'Preview asset not found'}), 404
    return send_file(asset_path, as_attachment=False)

@app.route('/crop', methods=['POST'])
def crop_media():
    try:
        data = request.get_json(silent=True) or request.form or {}
        file_id = data.get('file_id')
        output_type = (data.get('output_type') or 'video').lower().strip()

        if not file_id:
            return jsonify({'error': 'A valid file_id is required'}), 400
        safe_file_id = normalize_download_id(file_id)
        if output_type not in ('video', 'audio'):
            return jsonify({'error': 'output_type must be video or audio'}), 400

        progress = download_progress.get(safe_file_id)
        if not progress or progress.get('status') != 'finished':
            return jsonify({'error': 'File is not ready for cropping'}), 404
        file_path = progress.get('file_path')
        if not file_path or not os.path.exists(file_path):
            return jsonify({'error': 'Source file not found'}), 404

        media_info = get_media_info(file_path)
        if output_type == 'video' and not media_info.get('has_video'):
            return jsonify({'error': 'This file does not contain a video stream'}), 400
        if output_type == 'audio' and not media_info.get('has_audio'):
            return jsonify({'error': 'This file does not contain an audio stream'}), 400

        start_time = parse_time_value(data.get('start_time'))
        end_time = parse_time_value(data.get('end_time'))
        if end_time <= start_time:
            return jsonify({'error': 'End time must be greater than start time'}), 400
        duration = media_info.get('duration', 0.0)
        if duration > 0 and end_time > duration + 0.05:
            return jsonify({'error': 'End time exceeds media duration'}), 400

        if not check_ffmpeg():
            return jsonify({'error': 'ffmpeg is required for cropping'}), 500

        ext = 'mp4' if output_type == 'video' else 'mp3'
        out_file = tempfile.NamedTemporaryFile(delete=False, suffix=f'.{ext}', dir='/tmp')
        out_file.close()

        cmd = [
            'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
            '-ss', f'{start_time:.3f}', '-to', f'{end_time:.3f}',
            '-i', file_path
        ]
        if output_type == 'video':
            cmd.extend([
                '-map', '0:v:0',
                '-map', '0:a?',
                '-c:v', 'libx264',
                '-preset', 'veryfast',
                '-crf', '23',
                '-c:a', 'aac',
                '-b:a', '192k',
                '-movflags', '+faststart'
            ])
        else:
            cmd.extend([
                '-vn',
                '-c:a', 'libmp3lame',
                '-b:a', '192k'
            ])
        cmd.append(out_file.name)

        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0 or not os.path.exists(out_file.name) or os.path.getsize(out_file.name) == 0:
            if os.path.exists(out_file.name):
                os.remove(out_file.name)
            err = (result.stderr or 'Cropping failed').strip()
            return jsonify({'error': f'Cropping failed: {err[:300]}'}), 500

        source_name = os.path.splitext(progress.get('filename') or 'media')[0]
        safe_source_name = sanitize_filename(source_name, max_length=80)
        clip_name = f"{safe_source_name}_crop_{int(start_time)}_{int(end_time)}.{ext}"
        response = send_file(
            out_file.name,
            as_attachment=True,
            download_name=clip_name,
            mimetype='video/mp4' if output_type == 'video' else 'audio/mpeg'
        )

        @response.call_on_close
        def cleanup_clip():
            try:
                if os.path.exists(out_file.name):
                    os.remove(out_file.name)
            except Exception:
                pass

        return response
    except ValueError:
        return jsonify({'error': 'Invalid request data'}), 400
    except Exception:
        return jsonify({'error': 'Unable to process crop request'}), 500

# Cleanup function to remove old temporary files
def cleanup_old_files():
    """Clean up old files from progress tracking"""
    while True:
        time.sleep(3600)  # Run every hour
        try:
            current_time = time.time()
            to_remove = []
            
            for download_id in list(download_progress.keys()):
                progress = download_progress.get(download_id)
                # Remove entries older than 24 hours
                if progress.get('status') == 'finished':
                    file_path = progress.get('file_path')
                    if file_path and os.path.exists(file_path):
                        file_age = current_time - os.path.getctime(file_path)
                        if file_age > 86400:  # 24 hours
                            to_remove.append(download_id)
                            try:
                                if file_path and os.path.exists(file_path):
                                    os.remove(file_path)
                            except Exception:
                                pass
                            temp_dir = progress.get('temp_dir')
                            if temp_dir and os.path.exists(temp_dir):
                                shutil.rmtree(temp_dir, ignore_errors=True)
            
            for download_id in to_remove:
                if download_id in download_progress:
                    del download_progress[download_id]
                assets = crop_preview_assets.pop(download_id, None)
                if assets:
                    preview_dir = assets.get('dir')
                    if preview_dir and os.path.exists(preview_dir):
                        shutil.rmtree(preview_dir, ignore_errors=True)
                    
        except Exception as e:
            print(f"Cleanup error: {e}")

# Start cleanup thread
cleanup_thread = threading.Thread(target=cleanup_old_files, daemon=True)
cleanup_thread.start()

if __name__ == '__main__':
    # Print available cookie files
    print("=" * 60)
    print("Video Downloader Server Starting...")
    print("=" * 60)
    
    print("\nAvailable cookie files:")
    cookie_files = glob.glob(os.path.join(COOKIES_FOLDER, '*.txt'))
    if cookie_files:
        for file_path in cookie_files:
            filename = os.path.basename(file_path)
            print(f"  ✓ {filename}")
    else:
        print("  No cookie files found. Some platforms may not work.")
    
    # Verify yt-dlp is available
    try:
        result = subprocess.run([YT_DLP_PATH, '--version'], capture_output=True, text=True)
        if result.returncode == 0:
            print(f"\n✓ Using yt-dlp version: {result.stdout.strip()}")
        else:
            print(f"\n✗ Warning: yt-dlp not found at {YT_DLP_PATH}")
    except:
        print(f"\n✗ Warning: Could not run yt-dlp at {YT_DLP_PATH}")
    
    # Check ffmpeg
    if check_ffmpeg():
        print("✓ ffmpeg is available")
    else:
        print("✗ Warning: ffmpeg is not available. Video downloads may fail!")
        print("  Install ffmpeg:")
        print("    - Ubuntu/Debian: sudo apt-get install ffmpeg")
        print("    - macOS: brew install ffmpeg")
        print("    - Windows: Download from ffmpeg.org")
    
    print("\n" + "=" * 60)
    print(f"Server running at: http://localhost:5003")
    print("=" * 60)
    
    app.run(debug=True, host='0.0.0.0', port=5003)