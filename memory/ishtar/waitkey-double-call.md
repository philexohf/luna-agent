# waitKey-double-call

## 2026-08-11 22:49
OpenCV 脚本里 waitKey 双重调用的 bug：同一帧内连续调用两次 cv2.waitKey(delay)，会导致 (1) 每帧阻塞时间翻倍、帧率砍半；(2) 按键事件被第一个 waitKey 吃掉，第二个 waitKey 读不到键返回 -1，导致按 q 保存等分支永远不触发。正确写法：key = wait_key(delay) 存一次，再 if/elif 判断。典型案例 9_KalmanFilter_image.py 原代码两个 if 各调一次 wait_key(30)。修复后应改为单次调用 + if/elif 分支。
