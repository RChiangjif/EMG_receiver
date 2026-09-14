import cv2
import time

cap = cv2.VideoCapture("/dev/video0")
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))

cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
cap.set(cv2.CAP_PROP_FPS, 30)
prev_time = time.perf_counter()

while cap.isOpened():
  ok, frame = cap.read()
  if not ok:
    break

  current_time = time.perf_counter()
  fps = 1 / (current_time - prev_time)
  prev_time = current_time
  cv2.putText(
    frame,
    f"FPS: {fps:.1f}",
    (10, 30),
    cv2.FONT_HERSHEY_SIMPLEX,
    1,
    (0, 255, 0),
    2,
  )
  cv2.imshow("Camera", frame)
  if cv2.waitKey(1) in (ord("q"), 27) or cv2.getWindowProperty(
    "Camera", cv2.WND_PROP_VISIBLE
  ) < 1:
    break

cap.release()
cv2.destroyAllWindows()
