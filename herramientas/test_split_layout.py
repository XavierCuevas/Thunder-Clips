import cv2
import numpy as np

# Test Streamer Pro Split for IlloJuan
img_illo = cv2.imread("workspace/layout_IlloJuan.jpg")
h, w, _ = img_illo.shape # 1080, 1920

# 1. Cam crop: around face (183, 464).
# Target cam aspect 1080x600
cam_w = 480
cam_h = int(cam_w * 600 / 1080) # 266
cx = 183
cy = 464
x1 = max(0, min(w - cam_w, cx - cam_w // 2))
y1 = max(0, min(h - cam_h, cy - cam_h // 2))
cam_crop = img_illo[y1:y1+cam_h, x1:x1+cam_w]
cam_top = cv2.resize(cam_crop, (1080, 600), interpolation=cv2.INTER_LANCZOS4)

# 2. Gameplay crop: bottom 1080x1320 (ultra amplio para más contenido)
game_w = int(h * 1080 / 1320) # 883
gx1 = (w - game_w) // 2 + 100 # slightly offset from left cam
game_crop = img_illo[:, gx1:gx1+game_w]
game_bot = cv2.resize(game_crop, (1080, 1320), interpolation=cv2.INTER_LANCZOS4)

# 3. Stack vertically: 600 + 1320 = 1920!
full_illo = np.vstack([cam_top, game_bot])

# Draw a sleek 6px divider at y=597..603
full_illo[597:603, :] = [255, 200, 50] # Cyan/gold accent line

cv2.imwrite("workspace/test_streamer_pro_illo.jpg", full_illo)
print("IlloJuan Streamer Pro preview saved to workspace/test_streamer_pro_illo.jpg!")
