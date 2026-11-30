import { createElement, useState } from 'react';
import DirectoryPickerModal from '../components/DirectoryPickerModal';
import { chooseLocalPath as chooseLocalPathWithFallback } from '../utils/localPathPicker';

export function useDirectoryPicker(defaultOnSelectDirectory, onError, options = {}) {
  const [picker, setPicker] = useState(null);

  const openDirectoryPicker = (currentPath, onSelect = defaultOnSelectDirectory, options = {}) => {
    setPicker({
      initialPath: currentPath || '',
      mode: options.mode || 'directory',
      strings: options.strings,
      onSelect,
    });
  };

  const chooseLocalPath = ({
    mode = 'directory',
    initialPath = '',
    onSelected = defaultOnSelectDirectory,
    fetchImpl,
  }) => chooseLocalPathWithFallback({
    mode,
    initialPath,
    onSelected,
    openWebPicker: () => openDirectoryPicker(initialPath, onSelected, {
      mode,
      strings: options.strings,
    }),
    onError,
    fetchImpl,
  });

  const directoryPickerModal = Boolean(picker) && createElement(DirectoryPickerModal, {
    ...picker,
    onClose: () => setPicker(null),
  });

  return {
    chooseLocalPath,
    directoryPickerModal,
    openDirectoryPicker,
  };
}
