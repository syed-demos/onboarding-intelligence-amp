"""Compare the selfie with the photo printed on the document.

YuNet finds the largest face in each image and SFace turns each face into a
feature vector. The score is their cosine similarity. A low score sends the
application to a person. It never approves or rejects on its own.
"""

from pathlib import Path

from app.settings import model_dir

DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNIZER = "face_recognition_sface_2021dec.onnx"
MAX_SIDE = 1280

_detector = None
_recognizer = None


def models_ready() -> bool:
    return (model_dir() / DETECTOR).exists() and (model_dir() / RECOGNIZER).exists()


def _models():
    global _detector, _recognizer
    import cv2

    if _detector is None:
        _detector = cv2.FaceDetectorYN.create(str(model_dir() / DETECTOR), "", (320, 320), 0.7, 0.3, 5000)
        _recognizer = cv2.FaceRecognizerSF.create(str(model_dir() / RECOGNIZER), "")
    return _detector, _recognizer


def _load(path):
    import cv2

    image = cv2.imread(str(path))
    if image is None:
        return None
    height, width = image.shape[:2]
    scale = MAX_SIDE / max(height, width)
    if scale < 1:
        image = cv2.resize(image, (int(width * scale), int(height * scale)))
    return image


def _largest_face(image):
    detector, _ = _models()
    height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _, faces = detector.detect(image)
    if faces is None or len(faces) == 0:
        return None
    return max(faces, key=lambda f: f[2] * f[3])


def compare(document_path, selfie_path, crops_prefix: Path | None = None) -> dict:
    """Return the score and whether each image had a face. Never raises.

    With crops_prefix, the two aligned faces are saved beside the uploads as
    PREFIX-doc-face.png and PREFIX-selfie-face.png for the reviewer.
    """
    result = {"score": None, "document_face": False, "selfie_face": False, "error": ""}
    if not models_ready():
        result["error"] = "Face models are missing. Run python scripts/fetch_models.py"
        return result
    try:
        import cv2

        _, recognizer = _models()
        features = []
        for key, path in (("document", document_path), ("selfie", selfie_path)):
            image = _load(path) if path else None
            face = _largest_face(image) if image is not None else None
            if face is None:
                continue
            result[f"{key}_face"] = True
            aligned = recognizer.alignCrop(image, face)
            if crops_prefix is not None:
                name = "doc" if key == "document" else "selfie"
                cv2.imwrite(str(Path(f"{crops_prefix}-{name}-face.png")), aligned)
            features.append(recognizer.feature(aligned))
        if len(features) == 2:
            score = recognizer.match(features[0], features[1], cv2.FaceRecognizerSF_FR_COSINE)
            result["score"] = round(float(score), 4)
    except Exception as exc:
        result["error"] = str(exc)
    return result
