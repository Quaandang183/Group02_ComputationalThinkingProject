import React from 'react';
import { render, fireEvent, waitFor } from '@testing-library/react-native';
import ReplanFeedbackScreen from '../ReplanFeedbackScreen';
import * as tripService from '../../services/tripService';

jest.mock('../../services/tripService');

describe('ReplanFeedbackScreen - Luồng Tạo kế hoạch khác', () => {
  const mockNavigation = { navigate: jest.fn(), goBack: jest.fn() };
  const mockRoute = { params: { tripId: 101 } };

  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('cho phép chọn nhiều danh mục, nhiều chip lý do và cập nhật lịch trình mới', async () => {
    const mockNewDraft = {
      id: 101,
      status: 'DRAFT',
      itineraries: [{ id: 1, place_name: 'Khách sạn Villa Rộng Rãi', category: 'hotel' }],
    };
    (tripService.submitReplanFeedback as jest.Mock).mockResolvedValueOnce(mockNewDraft);

    const { getByText } = render(
      <ReplanFeedbackScreen navigation={mockNavigation as any} route={mockRoute as any} />
    );

    // 1. Chọn nhiều danh mục chưa ưng ý
    fireEvent.press(getByText('Khách sạn'));
    fireEvent.press(getByText('Ẩm thực'));

    // 2. Tích chọn các Chip lý do chi tiết
    fireEvent.press(getByText('Khách sạn không đủ rộng'));
    fireEvent.press(getByText('Không gian không chill'));

    // 3. Bấm nút xác nhận tạo lại kế hoạch
    fireEvent.press(getByText('Tạo lại kế hoạch'));

    // 4. Kiểm tra API được gọi đúng payload & điều hướng về PlanPreviewScreen
    await waitFor(() => {
      expect(tripService.submitReplanFeedback).toHaveBeenCalledWith(101, {
        categories: expect.arrayContaining(['hotel', 'food']),
        reasons: expect.arrayContaining([
          'Khách sạn không đủ rộng',
          'Không gian không chill',
        ]),
      });
      expect(mockNavigation.navigate).toHaveBeenCalledWith('PlanPreviewScreen', {
        tripData: mockNewDraft,
      });
    });
  });
});