import cv2
import numpy as np

img_peer = cv2.imread("workspace/layout_Peereira.jpg")
h, w, _ = img_peer.shape # 1080, 1920

# 1. Cam crop: around face (433, 727)
cam_w = 480
cam_h = int(cam_w * 600 / 1080) # 266
cx = 433
cy = 727
x1 = max(0, min(w - cam_w, cx - cam_w // 2))
y1 = max(0, min(h - cam_h, cy - cam_h // 2))
cam_crop = img_peer[y1:y1+cam_h, x1:x1+cam_w]
cam_top = cv2.resize(cam_crop, (1080, 600), interpolation=cv2.INTER_LANCZOS4)

# 2. Gameplay crop: bottom 1080x1320
# Center of game action in GTA San Andreas (right half)
game_w = int(h * 1080 / 1320) # 883
gx1 = (w - game_w) // 2 + 200 # offset to the right where gameplay is
gx1 = min(w - game_w, gx1)
game_crop = img_peer[:, gx1:gx1+game_w]
game_bot = cv2.resize(game_crop, (1080, 1320), interpolation=cv2.INTER_LANCZOS4)

# 3. Stack vertically: 600 + 1320 = 1920!
full_peer = np.vstack([cam_top, game_bot])
full_peer[597:603, :] = [255, 200, 50] # Cyan/gold accent line

cv2.imwrite("workspace/test_streamer_pro_peer.jpg", full_peer)
print("Peereira Streamer Pro preview saved to workspace/test_streamer_pro_peer.jpg!")
