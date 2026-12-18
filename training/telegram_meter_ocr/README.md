# Telegram meter OCR training data

This folder keeps two kinds of labels separate:

- `digit_annotations.csv` indexes individual digit images from a general
  0–9 dataset.
- `meter_readings.csv` indexes cropped meter displays and their complete,
  verified readings. This is the data that most closely matches RoomRent's
  meter-reading task.

Both manifests are intentionally empty until the corresponding images are
available locally and their labels are checked.

## Step-by-step training

The current trainer uses real meter-row crops, not the general 0–9 dataset.
Your isolated digit dataset can be useful for a separate per-digit classifier,
but `train_meter_ocr.ipynb` does not read `digit_annotations.csv` and cannot
use isolated digits to locate or read a complete meter row.

If one photo contains the room sign, water meter, and electricity meter, crop
it into three separate images first:

- one room-sign image for RoomRent's existing room-number OCR;
- one water meter-row image with only the four whole-number digits;
- one electricity meter-row image with only the five whole-number digits.

The sequence trainer uses only the water and electricity row images. It does
not train room-sign recognition. File names do not need to contain `water`,
`electricity`, or the room number; `meter_readings.csv` identifies the kind and
verified reading.

1. **Prepare meter crops.** From each authorized full meter photo, crop only
   the whole-number digit row. Straighten it, enlarge it, and adjust
   brightness/contrast if needed. Save the crop under `images/`, for example
   `images/electricity_001.jpg` or `images/water_001.jpg`.
2. **Verify the reading.** Check the crop against the physical meter. Keep
   all leading zeroes. Electricity readings have five digits; water readings
   have four. Do not include a decimal wheel or punctuation.
3. **Add a row to `meter_readings.csv`.** Each row is:

   ```csv
   image_path,meter_kind,reading,meter_group,split
   images/electricity_001.jpg,electricity,02594,meter_a,train
   images/water_001.jpg,water,0075,meter_b,validation
   ```

   `meter_group` is an anonymous ID for the physical meter. Keep every image
   from the same meter in one split. Use `train`, `validation`, and `test`.
   Do not put test images in training or validation.
4. **Collect enough examples.** Include several different meters, lighting
   conditions, angles, distances, and wear levels. A small set can test the
   flow, but it is not enough to prove that the model is safe for live use.
5. **Open `train_meter_ocr.ipynb`.** In Google Colab, upload the notebook,
   `train_meter_ocr.py`, `meter_readings.csv`, and the `images/` folder to the
   same training folder in Drive. Set `PROJECT_DIR` to that folder.
6. **Run the fixed-position trainer.** The current pilot model is trained by
   `train_meter_position.py`:

   ```text
   python training/telegram_meter_ocr/train_meter_position.py \
     --data-dir training/telegram_meter_ocr \
     --output-dir training/telegram_meter_ocr/model_output \
     --epochs 100 --batch-size 16 --train-all
   ```

   `--train-all` trains and evaluates on all 25 verified crops. It creates
   `model_output/meter_position_all.pt`. This is a pilot checkpoint, not a
   held-out generalization test.
7. **Check the result.** The test result must be reviewed by meter kind and
   by the complete reading. A target of 95% is only a benchmark, not a safety
   guarantee. If the model misses, inspect the crop and label, add more varied
   examples, and retrain. Keep manual confirmation before deployment.
8. **Test images and save the model.** Open `test_meter_ocr.ipynb`. Set
   `TEST_IMAGE_PATH` and `METER_KIND` for one crop, or set `TEST_FOLDER_PATH`
   and `METER_KIND` for a folder. Optional `EXPECTED_READING` or
   `EXPECTED_READINGS` values produce `PASS`/`MISMATCH`. Run the final save
   cell to copy the checkpoint to `saved_models/meter_position_all.pt`. The
   notebook does not require `meter_readings.csv`.

   You can also test from a terminal:

   ```sh
   python training/telegram_meter_ocr/test_meter_ocr.py \
     /absolute/path/to/meter_crop.jpg \
     --kind electricity \
     --expected 02594
   ```

   The script uses `model_output/meter_position_all.pt` by default. Use
   `--checkpoint /path/to/meter_position_all.pt` for another checkpoint.

If you want to use the existing 0–9 dataset in the same training pipeline,
first build or obtain a separate per-digit classifier. It still needs
localization/segmentation to find each digit in a meter row. That is different
from the sequence model in `train_meter_ocr.py`, so it requires additional
code and evaluation before it can replace the current OCR.

Use [train_meter_ocr.ipynb](train_meter_ocr.ipynb) in Google Colab to train and
evaluate the experimental sequence recognizer. Keep `train_meter_ocr.py`,
`meter_readings.csv`, and its images together in the folder configured by the
notebook. The notebook's final section loads the trained checkpoint and tests
the `test` rows, or one selected crop, against the verified labels. Training and
testing do not modify or replace RoomRent's current OCR.

For testing only, use [test_meter_ocr.ipynb](test_meter_ocr.ipynb). Set
`PROJECT_DIR`, `TEST_IMAGE_PATH`, and `EXPECTED_READING`, then run the cells in
order. The test notebook reads one image directly and does not require
`meter_readings.csv`. It does not train or edit the checkpoint.

## Individual digit dataset

- `image_path`: path to one image containing a single digit, relative to this directory.
- `label`: the digit shown, one character from `0` to `9`.
- `split`: `train`, `validation`, or `test`.

## Meter-reading images

- `image_path`: path to a crop containing the whole-number digit row, relative
  to this directory.
- `meter_kind`: `electricity` or `water`.
- `reading`: the full visible whole-number reading in Western digits, retaining
  leading zeroes. Use five digits for electricity and four for water. Exclude
  decimal wheels, units, and punctuation.
- `meter_group`: a de-identified ID for the physical meter. Keep all images
  from the same meter in the same split.
- `split`: `train`, `validation`, or `test`.

For each authorized meter photo, locate the display, crop and straighten the
whole-number row, then enlarge it and adjust brightness/contrast as needed.
Verify the reading against the physical meter before labeling; leave unclear
examples out rather than guessing. Keep the original photo separately if
authorized, but use the crop as the model input. Brightness, contrast, and
other training augmentations should be generated from the crop, not treated as
independent examples with different labels.

Keep crops from the same physical meter and source photo in one split to avoid
leaking near-identical examples between training and evaluation. Use
de-identified filenames; do not include Telegram chat details, account
identifiers, room signs, or unrelated personal information. Only add images
that are authorized for model training.

A general 0–9 dataset can help train a digit classifier, but it does not teach
the model to find a meter display or read a full row, and its digit style may
differ from mechanical meter wheels. RoomRent currently sends meter-row crops
to RapidOCR's sequence recognizer; a standalone digit classifier needs
localization/segmentation and a compatible inference path before it can replace
that recognizer. Evaluate on held-out meter photos before changing the Telegram
flow.
