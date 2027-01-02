"""YOLOX person detector for periodic counts, using the OpenCV Zoo ONNX model."""
import time

import cv2
import numpy as np

from services.detector.src.inference import DetectionResult

MODEL_PATH = "/opt/models/yolox.onnx"
MODEL_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"


class PeopleDetector:
    def __init__(self, score_threshold: float, model_path=MODEL_PATH):
        self.threshold = score_threshold
        cv2.setNumThreads(4)
        self.net = cv2.dnn.readNetFromONNX(str(model_path))
        grids, strides = [], []
        for stride in (8, 16, 32):
            x, y = np.meshgrid(np.arange(640 // stride), np.arange(640 // stride))
            grids.append(np.stack((x, y), axis=-1).reshape(-1, 2))
            strides.append(np.full((x.size, 1), stride))
        self.grid = np.concatenate(grids)
        self.stride = np.concatenate(strides)

    def detect(self, frame_bgr, *, roi=None):
        started = time.monotonic()
        height, width = frame_bgr.shape[:2]
        ratio = min(640 / width, 640 / height)
        resized = cv2.resize(frame_bgr, (int(width * ratio), int(height * ratio)))
        padded = np.full((640, 640, 3), 114, dtype=np.uint8)
        padded[:resized.shape[0], :resized.shape[1]] = resized
        self.net.setInput(cv2.dnn.blobFromImage(padded))
        predictions = self.net.forward()[0]
        if predictions.shape != (8400, 85):
            raise RuntimeError(f"Unexpected YOLOX output shape: {predictions.shape}")
        scores = predictions[:, 4] * predictions[:, 5]
        selected = (scores >= self.threshold) & (np.argmax(predictions[:, 5:], axis=1) == 0)
        candidates = predictions[selected]
        xy = (candidates[:, :2] + self.grid[selected]) * self.stride[selected]
        wh = np.exp(candidates[:, 2:4]) * self.stride[selected]
        boxes = np.concatenate((xy - wh / 2, wh), axis=1)
        scores = scores[selected]
        keep = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.threshold, .5)
        left, top, right, bottom = roi or (0., 0., 1., 1.)
        accepted = []
        for i in np.asarray(keep).ravel().astype(int):
            x, y = xy[i] / ratio
            if left <= x / width <= right and top <= y / height <= bottom:
                accepted.append(float(scores[i]))
        return DetectionResult(
            bool(accepted), max(accepted, default=0.), len(accepted),
            (time.monotonic() - started) * 1000,
        )
