# AUTO NAMER SCHEME for LectureConverter

## Goals

- Automatically create proper names for lecture files
- Automatically determine what type of recording a file is
- Automatically determine lecture name of series of lecture
- Draw from Human-Readable table files, likely in YAML or CSV format

## Types of Recording

These are the types of recordings that are attempting to be sorted between.

1. Lecture
  - Fits into regularly scheduled lecture hours
  - Usually 40-70 minutes
2. Sunday Service Lecture (for our specific use case)
  - Basically a lecture
  - But in early hours on a Sunday
3. Testimony
  - Usually 5-15 minutes

## Conventions

- A lecture shall be placed in the saved recordings directory under the name
  `w{WW} {Series}\\{Mmm}{DD}_hour{H}_{Series}_{NN}[Description].wav`
  - Example for 3 lectures of the same day than one different:
  ```
  w01 Importance of a Healthy Spirit\Jan02_hour1_ImportanceOfAHealthySpirit_04ImportanceOfTheMind.wav
  w01 Importance of a Healthy Spirit\Jan02_hour2_ImportanceOfAHealthySpirit_05ImportanceOfTheBody.wav
  w01 Importance of a Healthy Spirit\Jan02_hour3_ImportanceOfAHealthySpirit_06SoulsAndTheirImportanceLol.wav
  w26 Boldness\Jul17_hour1_Boldness_03.wav
  ```
  - where
    - `{WW}` is a 2-digit week number
    - `{Series}` is the lecture series name (using spaces in the folder name, but using CamelCase in the filename)
    - `{Mmm}` is a 3-letter month abbreviation
    - `{DD}` is a 2-digit day
    - `{H}` is the lecture hour of the day (sequential, usually ranging from 1 to 5)
    - `{NN}` is the 2-digit number of the lecture in the series (starting from 1)
    - `[Description]`is a user-specified optional description of the specific recording in the series
  - Notes:
    - Multiple lecture series may share a week. These will be sorted under their own folders marked `w{WW} {Series}`.
    - Some lectures may be desirable to sort in a folder without a week being marked. There shall be a checkbox to instead mark the folder name as cross-week that will instead name the folder as `!{Series}`
    - All attributes of the date of the lecture shall be derived from the filename of the lecture, which shall be expected to be in the format `RecordingYYYYMMDD_HHMMSS.wav`. <!-- TODO: real filename -->
    - The hour of the lecture can be derived by a few facts.
      - Recordings will typically be run through this system without going backward (except within each batch), thus usually not backtracking and being placed before the current time.
      - Throughout a day, it is not possible for two recordings to share a lecture hour typically, meaning that the hour is correctly placed sequentially after the previous hour of the day.
      - Recording filenames mark the start time of the recording
      - There are typical times of each lecture hour (this should be configurable)
        - hour 1: 09:30-10:20
        - hour 2: 10:35-11:25
        - hour 3: 11:30-12:20
        - hour 4: 15:00-15:50
        - hour 5: 15:55-16:45
        - hour 4: 19:15-20:05
        - hour 5: 20:10-21:00
      - Occasionally the second instance in the above table of hour 4 and hour 5 will be hour 6 and hour 7 respectively, but rarely
      - In this way, it is reasonable to determine a file's hour, using the primary method of checking every other file.
    - All aspects of the filename aside from the date shall be able to be overridden
- A testimony shall be placed in the testimony directory under the name
    `{Mmm}{DD}_Testimony_{Name}.wav`.
    See below for examples.
    ```
    Jan01_Testimony_John.wav
    Jan01_Testimony_Jane.wav
    Jan03_Testimony_Jill.wav
    Jan05_Testimony_Anthony.wav
    ```
    - `{Mmm}` is a 3-letter month
    - `{DD}` is a 2-digit day
    - `{Name}` is the name of the person giving the testimony.
    - Testimonies shall gather their names from the testimony table.
    - The name shall be modifiable by the user.
    - Testimonies shall be saved in the testimony directory and ALSO in the testimony archive directory.
- A Sunday Service Lecture shall be treated the same as a regular lecture with the exceptions as follows
    - Its series shall be automatically set to `!SundayServices`.
    - It shall not reflect `_hourX` in its name, nor be numbered in the series.

## Algorithm

Here is a pseudocode algorithm of what will be done to generate filenames (to be inspected and modified by the user).

```py
files = upload_directory.list_files().sort_by_date_and_time()
file_table = []

for file in files:
    length = get_length_of_file(file)
    filename = file.name # Recording20261123_100028.wav
    date = DateFromString("YYYYMMDD_HHMMSS", filename) # <DateTime: 2026-11-23T100028>
    new_filename = date.strftime("%Mmm%DD")+'_' # Nov23_ if length < 6000:
      name = get_testimony_name_from_table(date) # Michael
      new_filename += f"Testimony_{name}.wav" # Nov23_Testimony_Michael.wav
      file_table += ['T', filename, new_filename, {'date': date, 'name': name}]
      next

    if date.is_a_sunday():
        series = SUNDAY_SERVICE_SERIES
    else:
        # guess the series based on if there is another series with a folder for the week of the date
        series = get_series_from_indexing(date)
        # Fallback to the table
        series = get_series_from_table() if series is None
    
    folder = date.strftime("w%WW") + series if series != SUNDAY_SERVICE_SERIES
    
    hour = determine_hour_from_date_and_indexing(date) # account from indexing and also other files in the import directory
    series_index = determine_series_index(series, date, hour) # account from indexing and also other files in the import directory
    if series != SUNDAY_SERVICE_SERIES:
        new_filename += f"hour{hour}_{to_cammelcase(series)}_{series_index}.wav"
        file_table += ['L', filename, new_filename,
            {'sindex':series_index, 'date':date, 'lhour': hour, 'folder':folder, 'desc':''}]
        next
    new_filename += f"_{to_cammelcase(series)}.wav"
    file_table += ['S', filename, new_filename,
        {'date':date, 'lhour': hour, 'folder':folder, 'desc':''}]
```

## Tables

### Testimonies

There will be a list of testimony names with their date and time. If multiple share a time they shall be ordered by the order they appear in the file. This will be a CSV file.

Example:
```csv
2026-11-18,Morning,Joe
2026-11-19,Morning,Joseph
2026-11-20,Morning,Josiah
2026-11-20,Morning,Jomama
2026-11-21,Evening,Josephine
2026-11-22,Afternoon,Joella
```

### Lectures

There will be a list of lecture series. This will be full of lines containing 2-digit week numbers, a space, then the lecture series title. If these series titles have spaces, they will be used for the folder names and the filenames will be camel-cased versions. If they do not have spaces, then special characters (those unacceptable in windows filenames) shall be converted to underscores and this name shall be used for both the folder names and filenames. This will be a text file. Lines not beginning with `/\d+\s/` (one or more digit than a space) shall be ignored. An unknown lecture series shall be titled UnknownSeries.

Example:
```txt
11 Knowing The Way
12 Evenings of Time
13 Identity
14 Origination
```

## Inspection

An inspection shall begin by running the above algorithm (see pseudocode above).
The user will be presented with a columnar UI. The first column will be the old filename. The second will be a modifiable new filename. The third will be a set of four radio buttons, specifying 'L' (lecture), 'T' (testimony), 'S' (sunday service lecture), or 'D' as follows in the list below. These will be four unlabeled adjacent radio buttons followed by the selected option name (i.e. `()()(.)()Sunday Service`). The letters of the options shall be visible in the column heading (using a similar style to Windows File Explorer perhaps, where columns have labels at the top of the scrolly-column-box-thing).

- 'D' -- Do Not Use/Delete
  - To the right will be a checkbox asking weather to delete. If checked, the radio label will be "Delete", otherwise "Unused".
  - Files that have previously been marked as "Unused" shall remember this and be marked as "Unused" on next scan
- 'L' -- Lecture
  - To the right will be a checkbox of weather this is a cross-week series.
  - There will also be a box to change the description.
- 'S' -- Sunday Service Lecture
    - There will be a box to change the description.
    - That's it, these are really easy.
- 'T' -- Testimony
    - There will be a box to change the name.
    - There will also be a box of weather to archive immediately (and not store in testimony folder).
    - These are pretty easy too tbh.

The new name shall be freely changeable (with reversion applied to the date, text "wXX" (Week number in folder), and text "hour" (if applicable)). The '!' in the cross-week series folder names shall be removable. The new name shall show the folder name (if applicable, only relevant for types 'T' and 'S'), a platform-appropriate slash (`\\` for windows, `/` on *normal* operating systems). All paths shall be relative to their appropriate directories.

A checkbox at the bottom of the inspection pane shall specify weather to delete copied files. (this does not delete files marked "Unused".)
After inspection, all files will be copied to their relevant directories and (, if marked such,) be deleted off of the drive.
An inspection is finished using the "Confirm" button at the bottom of the inspection pane that shall be placed there on creation of the inspection pane.

## Configuration

There are small places of configuration to be specified other than the tables mentioned above.

### Testimonies

There shall be 2 folders specified for testimonies. The first will be the testimony folder (the folder where publicly available), the second will be the testimony archive folder (where testimonies are stored more generally). These folders are not necessarily relative to the recordings folder.

When a testimony is renamed and copied after being renamed (through the inspection GUI), it shall be copied into both directories.

A configurable threshold (in days) shall be specified of how long to keep testimonies publicly available, after which they will be deleted from the testimony folder, and only the archival copy shall remain.

### Recordings

A recordings folder shall be specified, into which these lecture folders shall be placed, and relative to which, all type 'S' and 'L' recordings shall be inserted.

A source directory shall be specified. This may be on a drive that does not currently exist. If so, it would be wonderful if the inspection pane was opened on insertion of this drive. Make it a checkbox though.

