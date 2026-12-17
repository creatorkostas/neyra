"""Check the installed native wake-listening VAD without capturing audio."""
import webrtcvad


def main():
    vad = webrtcvad.Vad(2)
    assert not vad.is_speech(bytes(640), 16000), "Silence must not count as speech"
    print("Hands-free native VAD import and 20 ms silence check passed.")


if __name__ == "__main__":
    main()
