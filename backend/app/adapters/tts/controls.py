"""Server-owned voice controls. The studio gets only supported choices and numeric bounds."""
from pathlib import Path

from app.voice_catalog import local_dir


def slider(label, default, low, high, step=.05):
    return dict(label=label, default=default, min=low, max=high, step=step)


def choices(label, default, options):
    return dict(label=label, default=default, options=options)


def voice_controls():
    folder = local_dir("local-kokoro")

    def installed(options):
        return {k: v for k, v in options.items()
                if folder and (Path(folder) / "voices" / f"{k}.pt").is_file()}

    return {
        "local-kokoro": {
            "english_voice": choices("English voice", "af_heart", installed({
                "af_heart": "Heart · American", "am_michael": "Michael · American", "bf_emma": "Emma · British"})),
            "voice": choices("Hindi voice", "hf_alpha", installed({
                "hf_alpha": "Alpha", "hf_beta": "Beta", "hm_omega": "Omega"})),
            "speed": slider("Speed", 1, .7, 1.5),
        },
        "local-dhvaani": {
            "speed": slider("Speed", 1, .7, 1.5),
            "steps": slider("Sampling steps", 8, 4, 32, 1),
            "guidance": slider("Guidance scale", 1., 0, 3),
            "seed": slider("Seed", 666, 0, 9999, 1),
        },
        "local-piper": {
            "speed": slider("Speed", 1, .7, 1.5),
            "noise_scale": slider("Voice variation", .667, 0, 1, .001),
            "noise_w_scale": slider("Rhythm variation", .8, 0, 1),
            "volume": slider("Volume", .9, .1, 1),
        },
        "local-pocket-indian-english": {
            "temperature": slider("Temperature", .3, 0, 1),
            "steps": slider("Sampling steps", 1, 1, 8, 1),
        },
        "bulbul-v4-flash": {
            "voice": choices("Speaker", "simran_en_customer", {
                "simran_en_customer": "Simran · Customer support", "shubh_en_narration": "Shubh · Narration"}),
            "pace": slider("Pace", 1, .5, 2),
            "pitch": slider("Pitch", 0, -.5, .5),
            "loudness": slider("Loudness", 1, .1, 2.5),
            "temperature": slider("Temperature", .6, .01, 1, .01),
        },
        "voxtral-mini-tts-3-1": {
            "voice": choices("Voice and delivery", "voice_3139", {
                "voice_3139": "Ananya · Indian", "gb_jane_neutral": "Jane · British",
                "gb_oliver_cheerful": "Oliver · British · Cheerful", "en_paul_neutral": "Paul · American",
                "en_paul_confident": "Paul · American · Confident"}),
        },
    }


def validate_controls(provider, values):
    controls = voice_controls().get(provider, {})
    for name, value in values.items():
        spec = controls.get(name)
        if not spec:
            raise ValueError("Voice control is not supported by the selected engine.")
        if "options" in spec:
            valid = value in spec["options"]
        else:
            valid = (type(value) in (int, float) and spec["min"] <= value <= spec["max"]
                     and (name not in {"steps", "seed"} or type(value) is int))
        if not valid:
            raise ValueError(f"Invalid value for {spec['label']}.")
