# opencv-np-int0

## 2026-08-12 00:00
OpenCV 项目中 cv2.boxPoints 返回 float32 数组，转整数绘制轮廓时常见 np.int0(box)。np.int0 是 np.intp 的废弃别名（指针大小整数，64 位= int64，32 位= int32），语义不明确且随平台变化。规范做法是显式用 np.int32。修复：7_findContours_image.py:21 和 9_CAMShift_camera.py:32 已从 np.int0 改为 np.int32。
