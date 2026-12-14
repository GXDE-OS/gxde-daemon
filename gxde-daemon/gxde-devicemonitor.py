#!/usr/bin/python3
import ctypes
import errno
import gi.repository
import pydbus
import os
import re
import struct

GLib = gi.repository.GLib
loop = GLib.MainLoop()

# /dev/video* 为摄像头设备，/dev/snd/pcmC*D*c 为 ALSA 采集（录音）设备，
# c/p 后缀分别表示 capture/playback，其余（如 controlC*、hwC*D*、seq、timer）
# 会被混音器等长期持有，不能作为占用依据
CAMERA_PATTERN = re.compile(r"^/dev/video\d+$")
MICROPHONE_PATTERN = re.compile(r"^/dev/snd/pcmC\d+D\d+c$")
DEVICE_PATTERN = (CAMERA_PATTERN, MICROPHONE_PATTERN)

# inotify：设备节点的 open/close 是占用状态变化的唯一来源，
# 用事件唤醒代替每秒轮询；目录 watch 用于处理热插拔导致的节点增删
IN_OPEN = 0x00000020
IN_CLOSE_WRITE = 0x00000008
IN_CLOSE_NOWRITE = 0x00000010
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_ONLYDIR = 0x40000000

DEVICE_WATCH_MASK = (IN_OPEN | IN_CLOSE_WRITE | IN_CLOSE_NOWRITE |
					 IN_DELETE_SELF | IN_MOVE_SELF)
DIR_WATCH_MASK = (IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO |
				  IN_ONLYDIR)
WATCHED_DIRS = ("/dev", "/dev/snd")
INOTIFY_EVENT = struct.Struct("iIII")
INOTIFY_BUFSIZE = 65536
RESCAN_DELAY_MS = 100

_libc = ctypes.CDLL(None, use_errno=True)
_inotify_init1 = getattr(_libc, "inotify_init1", None)
if _inotify_init1 is not None:
	_inotify_init1.argtypes = [ctypes.c_int]
	_inotify_init1.restype = ctypes.c_int
else:
	_libc.inotify_init.argtypes = []
	_libc.inotify_init.restype = ctypes.c_int

_inotify_add_watch = _libc.inotify_add_watch
_inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
_inotify_add_watch.restype = ctypes.c_int
_inotify_rm_watch = _libc.inotify_rm_watch
_inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
_inotify_rm_watch.restype = ctypes.c_int


def init_inotify():
	flags = os.O_CLOEXEC | os.O_NONBLOCK
	if _inotify_init1 is not None:
		fd = _inotify_init1(flags)
	else:
		fd = _libc.inotify_init()
		if fd >= 0:
			os.set_inheritable(fd, False)
			os.set_blocking(fd, False)
	if fd < 0:
		raise OSError(ctypes.get_errno(), "inotify_init failed")
	return fd


def add_watch(fd, path, mask):
	wd = _inotify_add_watch(fd, os.fsencode(path), mask)
	if wd < 0:
		err = ctypes.get_errno()
		raise OSError(err, os.strerror(err), path)
	return wd


def remove_watch(fd, wd):
	if _inotify_rm_watch(fd, wd) < 0:
		err = ctypes.get_errno()
		if err not in (errno.EINVAL, errno.EBADF):
			raise OSError(err, os.strerror(err))


def process_name(pid):
	try:
		with open("/proc/%s/comm" % pid) as file:
			return file.read().strip()
	except (IOError, OSError):
		return ""


# 扫描全部进程的 fd（需要 root 权限，可覆盖所有用户及系统服务进程），
# 链接目标指向 /dev/video* 视为摄像头被占用，指向 /dev/snd/pcmC*D*c 视为麦克风被占用
def read_usage():
	usages = [
		{"in_use": False, "procs": []},
		{"in_use": False, "procs": []},
	]
	for entry in os.listdir("/proc"):
		if not entry.isdigit():
			continue
		fd_dir = "/proc/%s/fd" % entry
		try:
			fds = os.listdir(fd_dir)
		except OSError:
			continue
		for fd in fds:
			try:
				target = os.readlink(os.path.join(fd_dir, fd))
			except OSError:
				continue
			for t in (0, 1):
				if DEVICE_PATTERN[t].match(target):
					usages[t]["in_use"] = True
					name = process_name(entry)
					if name and name not in usages[t]["procs"]:
						usages[t]["procs"].append(name)
	return usages


def device_paths():
	paths = []
	for directory in WATCHED_DIRS:
		try:
			entries = os.listdir(directory)
		except OSError:
			continue
		for entry in entries:
			path = os.path.join(directory, entry)
			if any(pattern.match(path) for pattern in DEVICE_PATTERN):
				paths.append(path)
	return paths


class DeviceMonitor(object):
	"""
		<node>
			<interface name='com.gxde.daemon.devicemonitor'>
				<method name='GetUsage'>
					<arg type='b' name='cameraInUse' direction='out'/>
					<arg type='b' name='micInUse' direction='out'/>
					<arg type='as' name='cameraProcs' direction='out'/>
					<arg type='as' name='micProcs' direction='out'/>
				</method>
				<signal name='UsageChanged'>
					<arg type='b' name='cameraInUse' direction='out'/>
					<arg type='b' name='micInUse' direction='out'/>
					<arg type='as' name='cameraProcs' direction='out'/>
					<arg type='as' name='micProcs' direction='out'/>
				</signal>
			</interface>
		</node>
	"""
	UsageChanged = pydbus.generic.signal()

	def __init__(self):
		self.usages = read_usage()
		self.inotify_fd = init_inotify()
		self.dir_watches = {}
		self.device_watches = {}
		self.rescan_source = None
		self.update_watches()
		GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self.inotify_fd,
							  GLib.IOCondition.IN, self.on_inotify, None, None)

	# 查询时强制刷新，避免 inotify 事件丢失后缓存一直停留在旧状态
	def GetUsage(self):
		usages = read_usage()
		if usages != self.usages:
			self.usages = usages
			self.UsageChanged(self.usages[0]["in_use"], self.usages[1]["in_use"],
							  self.usages[0]["procs"], self.usages[1]["procs"])
		return (self.usages[0]["in_use"], self.usages[1]["in_use"],
				self.usages[0]["procs"], self.usages[1]["procs"])

	# 启动时补扫一次已有节点；之后随目录/设备事件增删 watch
	def update_watches(self):
		current_dirs = set(self.dir_watches.values())
		for path in WATCHED_DIRS:
			if path in current_dirs or not os.path.isdir(path):
				continue
			try:
				wd = add_watch(self.inotify_fd, path, DIR_WATCH_MASK)
			except OSError:
				continue
			self.dir_watches[wd] = path

		wanted = set(device_paths())
		for path in list(self.device_watches):
			if path not in wanted:
				wd = self.device_watches.pop(path)
				try:
					remove_watch(self.inotify_fd, wd)
				except OSError:
					pass
		for path in wanted:
			if path in self.device_watches:
				continue
			try:
				wd = add_watch(self.inotify_fd, path, DEVICE_WATCH_MASK)
			except OSError:
				continue
			self.device_watches[path] = wd

	# 多个 open/close 短时间内连发时合并为一次扫描
	def schedule_rescan(self):
		if self.rescan_source is not None:
			return
		self.rescan_source = GLib.timeout_add(RESCAN_DELAY_MS, self.rescan)

	def rescan(self):
		self.rescan_source = None
		usages = read_usage()
		if usages != self.usages:
			self.usages = usages
			self.UsageChanged(self.usages[0]["in_use"], self.usages[1]["in_use"],
							  self.usages[0]["procs"], self.usages[1]["procs"])
		return False

	# inotify 只负责唤醒：事件到达时调用现有 read_usage() 保持进程名判断不变
	def on_inotify(self, fd, condition, user_data):
		while True:
			try:
				data = os.read(fd, INOTIFY_BUFSIZE)
			except (BlockingIOError, OSError):
				break
			if not data:
				break
			offset = 0
			need_update = False
			while offset + INOTIFY_EVENT.size <= len(data):
				wd, mask, cookie, name_len = INOTIFY_EVENT.unpack_from(data, offset)
				offset += INOTIFY_EVENT.size + name_len
			if mask & IN_Q_OVERFLOW:
				# inotify 队列溢出，事件可能丢失，必须全量重扫并重建 watch
				need_update = True
			elif wd in self.dir_watches:
				need_update = True
			elif mask & (IN_DELETE_SELF | IN_MOVE_SELF):
				need_update = True
			elif mask & (IN_OPEN | IN_CLOSE_WRITE | IN_CLOSE_NOWRITE):
				self.schedule_rescan()
			if need_update:
				self.update_watches()
				self.schedule_rescan()
		return True


# 检测是否以 root 运行
if (os.geteuid() != 0):
	print("Please run with root!")
	exit(1)

bus = pydbus.SystemBus()
monitor = DeviceMonitor()
bus.publish("com.gxde.daemon.devicemonitor", monitor)
loop.run()
