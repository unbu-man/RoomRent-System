# Telegram meter OCR

Start with [the full-photo notebook](notebooks/train_yolo_ocr.ipynb) for a room sign,
water meter or electricity meter. For two pre-cropped rows, open
[the crop tester](notebooks/test_model.ipynb). Always verify readings before billing.

**Model roadmap** · [Read a photo](#how-v6-reads-a-photo) · [Train the models](#how-v6-is-trained) · [Test cropped rows](#how-the-crop-tester-works)

## Quick start

Run these commands from `training/telegram_meter_ocr/` with the local v6 weights in
`runs/`. Inference uses the original photo directly. It does not rebuild the dataset.

```sh
source .venv/bin/activate
python -m ocr.read_display --photo dataset/images/IMG_8477.JPG --summary
python -m unittest discover -s tests
```

On a new machine, follow the [setup and training steps](#train-just-the-base-models-from-scratch-on-a-new-machine).
The v6 checkpoints live outside Git. A fresh clone needs those files to reproduce
the saved predictions.

## How v6 reads a photo

The [full-photo reader](ocr/read_display.py) loads two models. YOLO locates the
display. The digit classifier reads the straightened row. Both run locally.

```mermaid
flowchart TD
    photo([One phone photo]) --> pose["YOLO26n-Pose · 416 px<br/>Classify the display and locate both ends of the row"]
    pose --> found{"One display with<br/>usable endpoints?"}
    found -->|No| none["No reading<br/>Retake or inspect the photo"]
    found -->|Yes| align["Match the class template<br/>Straighten and crop the whole-number row"]
    align -->|Poor alignment| none
    align -->|Clear row| split["Separate the digits<br/>Electricity 5 · Water 4 · Room 3"]
    split --> cnn["Digit CNN · 24 × 32 px per digit<br/>Compare five shifted views"]
    cnn --> check["Recheck uncertain water digits<br/>Flag covered electricity digits"]
    check --> known{"Every digit accepted?"}
    known -->|Yes| reading["Suggested reading<br/>Example 00243"]
    known -->|No| special{"One uncertain digit with<br/>enough specialist evidence?"}
    special -->|Yes| estimate["Estimate only · Example 00594<br/>reading stays null"]
    special -->|No| partial["Partial result · ? marks uncertainty<br/>reading stays null"]
    reading --> human([Human review before billing])
    estimate --> human
    partial --> human
    none --> human
```

The first pass requires a digit score of at least 0.60, agreement from at
least four of five views and a digit other than the unreadable class.
The [water wheel checks](ocr/wheel_ocr.py) can recover a centered digit.
A covered electricity digit or moving final water wheel may produce an
estimate. Every result has `review_required=True`. This experiment never
updates a bill or sends a Telegram message.

## How v6 is trained

The default run splits **original photos before augmentation**. The separate
[80/10/10 experiment](#801010-comparison) uses a different partition.

```mermaid
flowchart TD
    source["60 photos · 20 per class<br/>60 annotated rows · 48 complete readings"]
    source --> split["Group by source and split originals"]
    split --> train["44 training photos<br/>37 complete readings"]
    split --> val["9 validation photos<br/>6 complete readings"]
    split --> test["7 test photos<br/>5 complete readings"]
    train --> pose["Compact detector<br/>44 originals + 44 augmented views"]
    train --> digits["Digit CNN<br/>Aligned crops, partial labels and synthetic digits"]
    pose --> detector["YOLO26n-Pose<br/>compact/weights/best.pt"]
    digits --> experts["Train water and obstruction specialists<br/>Refine covered digits for v6"]
    experts --> reader["OCR weights and templates<br/>digits_v6.pt"]
    detector --> eval["Evaluate the combined reader"]
    reader --> eval
    val -->|Compare settings| eval
    eval --> final["Check type and exact full readings"]
    test -->|Held-out photos| final
```

Both checkpoints live under `runs/`. The [training notebook](notebooks/train_yolo_ocr.ipynb)
loads them by default. Running a prediction skips the training steps.

## How the crop tester works

[test_model.ipynb](notebooks/test_model.ipynb) uses the earlier
[fixed-position model](legacy/train_meter_position.py). Supply upright meter
rows and the meter type yourself. This path skips YOLO and the v6 checks.

```mermaid
flowchart LR
    crop["Cropped row<br/>+ meter type"] --> prep["Grayscale and resize<br/>256 × 48 canvas"]
    prep --> net["Shared CNN<br/>5 position classifiers"]
    net --> out["Electricity · 5 digits<br/>Water · 4 digits"]
    out --> compare["Compare with expected text<br/>Keep leading zeros"]
```

## Folder guide

| Folder | Contents |
| --- | --- |
| [notebooks/](notebooks/) | Interactive training and testing |
| [ocr/](ocr/) | Full-photo detection, alignment, digit recognition and training |
| [dataset/](dataset/) | Original photos, meter crops, examples, labels and splits |
| [models/](models/) | Pretrained YOLO weights and the crop-only pilot checkpoint |
| `runs/` | Local trained detectors, readers, metrics and experiment logs |
| [tests/](tests/) | Automated checks for the full-photo reader |
| [legacy/](legacy/README.md) | Older crop-only trainers, inference and setup instructions |

The notebooks create `generated/` on demand for training. CSV paths start at
`dataset/`. Keep the original images and labels together when moving the project.

## Full photos with YOLO26n-Pose and OCR

Open [train_yolo_ocr.ipynb](notebooks/train_yolo_ocr.ipynb) to inspect examples, retrain or try
a full phone photo. The local pilot uses the smaller 416-pixel detector training run
and a separately trained digit classifier. The notebook uses that pilot by default.
Set `retrain_covered = True` to repeat the v6 run. Set
`retrain_difficult = True` to include both v5 classifiers,
`retrain_ocr = True` to include base OCR training, or `train_new = True` to
also train YOLO. Run the commands below from `training/telegram_meter_ocr`.

The model learns three photo types. Electricity has five digits, water has four,
and a room sign has three. The two pose landmarks are the left and right edges
of the whole-number row **in reading order**, halfway up the digits. This
ordering lets an upside-down water meter be straightened before recognition.
The reader refines the alignment with a mean template for that class, then reads
each digit with a shared CNN. It keeps leading zeros and skips the decimal wheel.
It expects one display per photo. It never writes to RoomRent or Telegram.

### 80/10/10 comparison

Section 8 of the notebook runs the saved experiment. The fixed assignments in
[split_80_10_10.csv](dataset/split_80_10_10.csv) are applied to 60 originals before
generating any variants. Each class has 16 training, two validation and two
test photos. The 48 complete reading labels divide into 38, 5 and 5.

The new training set includes four former holdouts. IMG_8442, IMG_8455 and
IMG_8467 have no complete reading. IMG_8466 adds a labeled room sign. All
previous training sources stay in training. The two potential repeats
IMG_8436 and IMG_8478 stay together. The five labeled test photos are
unchanged. Both pipelines below use the same validation and test inputs.

| Pipeline | Threshold | Validation exact | Test exact | Validation type | Test type |
| --- | ---: | ---: | ---: | ---: | ---: |
| v6 | 0.25 | 4/5 | 5/5 | 4/6 | 6/6 |
| 80/10/10 | 0.25 | 3/5 | 4/5 | 3/6 | 5/6 |

The original v6 remains the default. The new pipeline withheld three labeled
readings. It found two possible displays in each of IMG_8451 and IMG_8452
and could not resolve the last wheel in IMG_8478. V6 missed only IMG_8451
on the matched set. The original validation set included one additional
labeled photo, so its earlier 10/11 result uses a different denominator.

Exact means both the class and every digit matched the complete label.
The type columns include unlabeled photos. Estimates and missed detections
count as misses for exact readings. There are only five labeled photos per
evaluation split, so each reading changes the percentage by 20 points.
These photos were already examined during development.

The new YOLO26n-Pose detector trained for 32 epochs at 416 pixels with
96 training images. We tried a new digit reader on 2,470 crops, another
pass on 3,686 crops, and fine-tuning the v6 digit reader on the same 3,686
crops. The covered-digit and moving-wheel specialists came from v6. No
additional labeled electricity or water photos were available. These
training choices mean any difference cannot be attributed solely to the split.

The selected reader was `transfer`. Selection used exact full-photo
validation readings at thresholds 0.25, 0.50 and 0.75, keeping the lowest
threshold on ties. Aligned validation rows, individual digits and loss broke
ties between readers. See `runs/split80/selection.json` and
`runs/split80/comparison.json` for the details.

```sh
python -m ocr.experiment_80
python -m ocr.read_display --photo dataset/images/IMG_8477.JPG --detector runs/split80/weights/best.pt --ocr runs/split80/weights/reader.pt --size 416 --confidence 0.25
python -m ocr.experiment_80 --train --name replay80 --device cpu --save
```

The last command trains a fresh run. Use a new name for each run. The
experiment uses `generated/split80` and sets `ROOMRENT_SPLIT` only in its
own process. The original labels and v6 weights remain unchanged.

### OCR v6 single predictions

The default checkpoint is `runs/digits_v6.pt`. The new classifier for
covered electricity digits sees the original grayscale cell alongside
a version with reduced glare and shadows. YOLO, the base reader and the
water classifier retain their previous weights. The notebook displays
one `prediction` per photo when possible. When `estimated` is true,
`reading` stays null. Verify each suggestion against the meter.

| Example | Prediction | Review |
| --- | --- | --- |
| 1 | `00243` | Electricity |
| 2 | `0039` | Water, last wheel rechecked |
| 3 | `00594` | Estimate, second digit covered |
| 4 | `0076` | Estimate, last wheel moving |
| 5 | `00590` | Electricity |

Photo 3 is particularly uncertain. The reader adjusts the visual scores
for covered digits using the relative frequency of each digit at its position,
with one count added per class. Fourteen of 15 training photos had a zero
in the second position. For v6, disabling this adjustment on the original
photo gave the same prediction. The digit is still obstructed, and this
frequency pattern may mislead the model on other meters. Retake the photo with the
digit visible. For photo 4, the reader assumes an increasing register and
uses the upper numeral as the last completed unit. It requires two consecutive
shapes and agreement from the wheel classifier. If the initial alignment
fails, both a +3° and a −3° rotation must give the same pair. A 9 to 0
transition can affect other wheels, so the estimate is withheld.

### Retraining and comparison

The v6 run fine-tuned the v5 covered-digit classifier for 14 epochs.
Every epoch generated 8,000 new examples in memory. Of these, 3,600 were
digits from the 15 labeled training meters with glare and dark marks rising
from below, 2,400 used more general obstructions on those meters, and 2,000
were rendered digits split evenly between the two types of obstruction.
All five example photos stayed out of OCR training.

Epoch 8 had the highest combined validation count, with 218/300 on standard
masks and 233/300 on lower obstructions. The v5 counts were 224 and 195.
Selection used both validation sets and preceded the following comparisons.

| Simulated test | v5 visual only | v6 visual only | v5 with position | v6 with position |
| --- | ---: | ---: | ---: | ---: |
| Marks rising from below | 392/1,000 | 600/1,000 | 532/1,000 | 667/1,000 |
| Standard masks, original set | 140/300 | 155/300 | 170/300 | 176/300 |
| Standard masks, additional set | 471/1,000 | 515/1,000 | 561/1,000 | 580/1,000 |

All simulations in this table reuse ten digits from two held-out meters.
These are tests of individual digit classification. The five full photos
overlap earlier development and evaluation data. Photos 3 and 4 lack
verified full readings. Both estimates stayed the same across seven resized
or recompressed variants per image. Consistency does not verify accuracy.

To repeat the v6 run, choose a new checkpoint path and keep the v5 weights.
The notebook can also rebuild v5 starting from v4, and the optional base
retraining uses v2. For training results see `runs/ocr_v6_training.txt`.

```sh
python -m ocr.train_covered --start runs/digits_v5.pt --checkpoint runs/replay/digits_v6.pt --epochs 14
python -m ocr.read_display --ocr runs/replay/digits_v6.pt --photo dataset/examples/electricity_obstructed.jpg --summary
python -m unittest discover -s tests
```

The compact detector ran for 32 epochs with one extra view per training photo
(88 inputs). To repeat the detector setup, run
`python -m ocr.prepare_displays --out generated/compact --copies 1 --rows 0`,
then `python -m ocr.train_displays --data generated/compact --size 416 --epochs 32 --device mps --name compact_replay`.

For Colab, create a private ZIP from this training folder when needed.
Run this command in Bash or Zsh with the local checkpoints in place.

```sh
(
  cd ../../.. || exit 1
  d=RoomRent-System/training/telegram_meter_ocr
  zip "$d/runs/RoomRent-YOLO-OCR-v6.zip" \
    "$d"/{README.md,requirements-yolo.txt,notebooks/train_yolo_ocr.ipynb} \
    "$d"/dataset/{display_labels,partial_digits,split_80_10_10}.csv \
    "$d"/ocr/*.py "$d"/tests/*.py \
    "$d"/dataset/images/*.JPG "$d"/dataset/examples/*.jpg \
    "$d"/runs/digits_v*.pt "$d"/runs/ocr_v*_training.txt \
    "$d"/runs/{compact,split80}/{weights/*.pt,results.csv} \
    "$d"/runs/split80/{comparison.json,selection.json,ocr_training.txt}
)
```

The ZIP contains original property photos. Keep it private. Extract it into
My Drive so `RoomRent-System/training/telegram_meter_ocr` is directly below
My Drive. Open `notebooks/train_yolo_ocr.ipynb` in Colab and choose a GPU runtime for
retraining. The notebook rebuilds the generated dataset where it runs.

### Try the local pilot

Section 6 of the notebook runs all five example photos. Edit the `photos` list
there to change the inputs. The three files in `dataset/examples/` are for inference
only. The other two photos already exist under `dataset/images/`. The notebook
displays each crop inline and automatically removes its temporary files.

```sh
.venv/bin/python -m ocr.read_display --photo dataset/images/IMG_8419.JPG \
  --detector runs/compact/weights/best.pt --size 416 --crop runs/check-8419.jpg
```

Use a fresh crop filename each time or omit `--crop`. A null reading calls for manual review.
The reader can still supply an estimate under `prediction`. The scores are diagnostic values, not calibrated
probabilities. Check **every** suggested digit against the original, especially
on rolling wheels. Keep the existing manual confirmation for billing.

### Train just the base models from scratch on a new machine

Use Python 3.12. The training environment is independent from the web app.
The first detector run downloads the official pretrained `models/yolo26n-pose.pt`.
See the [Ultralytics pose guide](https://docs.ultralytics.com/tasks/pose/).

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-yolo.txt
python -m ocr.prepare_displays
python -m ocr.check_displays
python -m ocr.train_displays --device mps --size 640 --batch 4 --epochs 45
python -m ocr.augment_ocr
python -m ocr.display_ocr --extra generated/extra --checkpoint runs/displays/digits.pt
python -m ocr.read_display --evaluate val --detector runs/displays/weights/best.pt --size 640 --ocr runs/displays/digits.pt
python -m ocr.read_display --photo dataset/images/IMG_8421.JPG --detector runs/displays/weights/best.pt --size 640 --ocr runs/displays/digits.pt
```

Use `--device 0` for CUDA or `--device cpu` for CPU. The first full run uses
`runs/displays/weights/best.pt`. For another run specify a fresh `--name`, change
the OCR checkpoint path too, and pass the new `--detector` and `--ocr` to the reader.
Use `--evaluate test` only after selecting the model on validation data.
The OCR training report measures manually aligned rows. The reader evaluates
original full photos and counts missing suggestions as misses. Neither result
estimates real-world reliability with so few examples.

### Data and quality checks

[display_labels.csv](dataset/display_labels.csv) is the source for this workflow. It contains
20 photos of each type. The annotations are visual transcriptions, pending
confirmation against the physical meters. Twelve readings are blank because
of unclear digits, rolling wheels or contradictory original labels. Those photos
still train or evaluate localization. In particular, IMG_8467 shows an electricity
meter despite the old water label. IMG_8439 has ambiguous wheels. Do not mix
the old pilot checkpoint, crops or splits with this experiment.

| Partition | Original photos | YOLO images | Labeled originals | OCR crops |
| --- | ---: | ---: | ---: | ---: |
| Training | 44 | 1,100 | 37 | 2,405 + 1,184 = 3,589 |
| Validation | 9 | 9 | 6 | 6 |
| Test | 7 | 7 | 5 | 5 |

[partial_digits.csv](dataset/partial_digits.csv) adds 17 readable positions and seven
uncertain wheel positions from six training photos with incomplete readings.
Only add training rows that have a blank reading in the main CSV. A question
mark means the wheel is visually unreadable. Omit a photo if you simply
lack its label. The reader also trains on 3,850 generated digit and rejection
examples in memory, with small random shifts, scale changes and noise.
These are training variations, not new physical meters.

Only training photos get variations. These include rotation, translation, zoom,
contrast, brightness, mild blur, noise and JPEG compression. Flips are disabled.
The generator keeps one resized base view per source and uses a fixed seed.
`--copies 24 --rows 64` are the defaults. To request more, use a new directory,
for example `python -m ocr.prepare_displays --out generated/larger --copies 48 --rows 96`.
Pass `--data generated/larger` to the checker and both training scripts.
The generator refuses to overwrite directories. Regenerate after moving the
project because the YOLO YAML contains an absolute path. Generated data, local
weights and runs are ignored by Git.

For more useful examples, photograph **different meters and readings**, including
other lighting, distance, angle and glare. Water has just seven training photos
with usable readings. Prioritize those and get a clear view of the last wheel.
Use one row per original in the CSV. Store x and y as fractions of the upright
photo width and height. Leave uncertain readings blank, and keep the same
physical meter or sign in one group and split. Group IDs here are provisional
because physical IDs are unavailable. IMG_8436 and IMG_8478 are held together
as possible repeats. Verify identities before treating the split as independent.
Run the checker again after edits. More variants of a single photo cannot
replace independent evaluation photos.
