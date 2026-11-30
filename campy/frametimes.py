"""
Frame times, written to disk while the recording runs.

frametimes.npy holds a 2 x frames array: campy's frame number (first frame =
1), and the camera's timestamp in seconds from its first frame. It used to be
built up in Python lists and saved when the camera closed: memory grew with
the recording (about 110 bytes a frame), and a recording that stopped without
closing (campy killed or crashed) saved none of it.

Now the file grows as frames arrive, a batch about every second, and is a
valid .npy after every batch: the frames are written first, then the header,
padded to a fixed size, is rewritten in place to say how many it holds. A
recording cut short keeps its frame times up to the last batch.

The array is stored column by column (the .npy format's fortran_order), so
that each frame's column can be appended; np.load returns the same 2 x frames
array, of the same values, as before.
"""
import os, struct
import numpy as np

HEADER_BYTES = 128 # the whole .npy header, a multiple of 64 as numpy writes it, with room for any shape


class FrameTimes:
	"""
	One camera's frametimes.npy, written every `every` frames, and the rest
	at Close. A timestamp of NaN (one that couldn't be read) stays NaN.
	"""

	def __init__(self, filename, every):
		self.filename = filename
		self.every = max(1, int(round(every)))
		self.file = None # opened with the first batch: no file for a camera that grabbed nothing
		self.written = 0 # frames in the file
		self.batch = [] # frames not yet in it
		self.failed = False
		self.first = np.nan # the first frame's timestamp (the first that has one)
		self.last = 0.0 # the last timestamp, from the first
		self.lastFrameNumber = None

	@property
	def count(self):
		return self.written + len(self.batch)

	def Add(self, frameNumber, timeStamp):
		if np.isnan(self.first) and np.isfinite(timeStamp):
			self.first = timeStamp
		timeFromFirst = timeStamp - self.first
		if np.isfinite(timeFromFirst):
			self.last = timeFromFirst
		self.batch.append((frameNumber, timeFromFirst))
		self.lastFrameNumber = frameNumber
		if len(self.batch) >= self.every:
			try:
				self.Write()
			except Exception as e:
				# Kept, and tried again with the next batch and at Close
				if not self.failed:
					print("Could not write {} ({}): trying again.".format(self.filename, e), flush=True)
				self.failed = True

	def WriteHeader(self):
		text = "{{'descr': '<f8', 'fortran_order': True, 'shape': (2, {}), }}".format(self.written)
		text = text.ljust(HEADER_BYTES - 11) + "\n" # magic, version and length take 10 bytes
		self.file.seek(0)
		self.file.write(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(text)) + text.encode("latin1"))

	def Write(self):
		if not self.batch:
			return
		if self.file is None:
			os.makedirs(os.path.dirname(self.filename), exist_ok=True)
			self.file = open(self.filename, "wb")
			self.WriteHeader()
		# The frames go in first and the header after, so that a file cut off
		# between the two still says only what it holds (np.load reads that
		# many). Each frame is one column of 2 values: column by column.
		self.file.seek(HEADER_BYTES + self.written * 16)
		self.file.write(np.asarray(self.batch, dtype="<f8").tobytes())
		self.written += len(self.batch)
		self.batch = []
		self.WriteHeader()
		self.file.flush()

	def Close(self):
		try:
			self.Write()
		finally:
			if self.file is not None:
				try:
					self.file.truncate(HEADER_BYTES + self.written * 16) # a write that failed part way
				finally:
					self.file.close()
