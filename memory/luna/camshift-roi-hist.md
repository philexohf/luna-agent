# camshift-roi-hist

## 2026-08-12 00:00
CAMShift 目标跟踪的标准流程：先基于初始 ROI 区域建立颜色直方图（cv2.calcHist 用 roi 的 HSV），再在整帧做反向投影 cv2.calcBackProject 跟踪。原 9_CAMShift_camera.py 的 bug：hist 用整帧 frame 而非 roi 建立，且 roi 变量未使用。修复：改为 hsv_roi = cvtColor(roi)，hist 基于 hsv_roi 计算。这是 CAMShift 正确性的关键——直方图必须锁定初始目标区域的颜色分布。
