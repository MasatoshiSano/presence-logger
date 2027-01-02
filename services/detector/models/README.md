# MediaPipe models

Place `efficientdet_lite0.tflite` here before building the detector image.

Download:
```bash
wget -O efficientdet_lite0.tflite \
  https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float32/latest/efficientdet_lite0.tflite
```

The file is ignored by git (`*.tflite` is in `.gitignore`); only this README is tracked
via `models/.gitkeep`.

## 人数計測（YOLOX）

人数計測専用イメージを再ビルドする場合は、次のモデルをこのディレクトリに置きます。
既存の入退室検知用 EfficientDet Lite0 も引き続き利用できます。

```sh
curl -fL -o yolox.onnx https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_yolox/object_detection_yolox_2022nov.onnx
echo 'c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063  yolox.onnx' | sha256sum -c -
```

[OpenCV Zoo の YOLOX](https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_yolox)（Apache 2.0）。
ライセンスは YOLOX-LICENSE.txt に同梱しています。オフライン追加パッケージには検証済みモデルを含むイメージが入ります。
